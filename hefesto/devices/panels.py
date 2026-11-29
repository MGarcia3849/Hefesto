"""Offline device profiles, bounded write grants, and declarative control panels."""
from __future__ import annotations

import copy
import json
import re
import time
import uuid
from typing import Any, Callable

from hefesto import guard
from hefesto.util import HefestoError

SCHEMA_VERSION="0.1.0"
WIDGETS=("status_badge","metric_readout","toggle_button","action_button","slider_bounded")
WIDGET_RULES={"status_badge":("read","boolean"),"metric_readout":("read","integer"),"toggle_button":("write","boolean"),"action_button":("write","trigger"),"slider_bounded":("write","integer")}
PANEL_POLICY={"allow_dynamic_code":False,"require_verified_profile":True,"require_write_confirmation":True}
TRANSPORTS=("ble","usb","nfc","mqtt","official_api")
PLATFORMS=("windows","linux","android")
ACCESS=("read","write")
VALUE_KINDS=("boolean","integer","trigger")
SAFETY_CLASSES=("benign",)
PROFILE_STATUS=("draft","verified","revoked")
EVIDENCE_KINDS=("official_documentation","vendor_specification","lab_test")
FORBIDDEN_TOKENS=("args","argv","cmd","code","command","eval","exec","script","shell")
FORBIDDEN_KEYS=("args","argv","cmd","code","command","command_line","eval","exec","script","shell","shell_command","html","javascript","on_click","onclick","expression","template","src","href","url")
MAX_WIDGETS=32
MAX_PANEL_BYTES=65536
MAX_GRANT_TTL=3600
MAX_GRANT_USES=100
PROFILE_FIELDS=("profile_id","version","transport","status","compatibility","evidence","actions")
COMPATIBILITY_FIELDS=("models","firmware","platforms")
EVIDENCE_FIELDS=("kind","reference","sha256","reviewed_by","reviewed_at")
ACTION_FIELDS=("action","label","access","kind","target","safety","minimum","maximum","step")
DEVICE_FIELDS=("device_id","transport","model","firmware","platform","ownership")
GRANT_SPEC_FIELDS=("device_id","profile_id","profile_version","actions","approved_by","ttl_seconds","max_uses")
GRANT_FIELDS=("grant_id","device_id","profile_id","profile_version","actions","approved_by","max_uses","granted_at","expires_at")
PANEL_FIELDS=("schema_version","panel_id","title","device_id","profile","allow_dynamic_code","require_verified_profile","require_write_confirmation","widgets")
PROFILE_REF_FIELDS=("profile_id","version")
WIDGET_FIELDS=("widget_id","type","label","action")
BOUND_FIELDS=("minimum","maximum","step")
RESULT_FIELDS=("device_id","profile_id","profile_version","action","access","value","observed_at")
REASONS=("invalid_profile","missing_evidence","duplicate_profile","unknown_profile","profile_not_verified","unsafe_action","invalid_device","device_not_authorized","incompatible_device","unknown_action","not_readable","not_writable","invalid_value","confirmation_required","approval_required","invalid_grant","authorization_required","authorization_expired","authorization_revoked","authorization_exhausted","out_of_scope","permission_denied","invalid_connection","invalid_endpoint","plaintext_credentials","invalid_secret_ref","secret_unavailable","transport_unavailable","transport_failed","invalid_reading","invalid_panel","dynamic_code","widget_not_allowed","widget_mismatch","bounds_exceeded","unknown_widget")
_SEMVER=re.compile(r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\Z")
_IDENT=re.compile(r"[a-z][a-z0-9]*(?:[._-][a-z0-9]+)*\Z")
_TARGET=re.compile(r"[a-z0-9][a-z0-9_.:/-]{0,127}\Z")
_DEVICE=re.compile(r"dev-[0-9a-f]{16}\Z")
_FORBIDDEN_PATTERN=re.compile(r"(^|[._-])(?:"+"|".join(FORBIDDEN_TOKENS)+r")($|[._-])",re.I)
_TEXT_BAD=re.compile(r"[<>{}$`\\\x00-\x1f\x7f]|javascript\s*:",re.I)

class DeviceControlError(HefestoError):
    """Safe control-plane error; its message never echoes untrusted values."""
    def __init__(self,reason:str):
        self.reason=reason if reason in REASONS else "invalid_panel"
        super().__init__(f"Device control: {self.reason}.")

def _fail(reason:str)->None: raise DeviceControlError(reason)
def _ident(value:Any)->bool: return isinstance(value,str) and len(value)<=64 and _IDENT.fullmatch(value) is not None
def _plain(value:Any,maximum:int=80)->bool: return isinstance(value,str) and 1<=len(value)<=maximum and _TEXT_BAD.search(value) is None
def _copy(value:Any)->Any: return copy.deepcopy(value)
def _device_valid(device:Any)->bool:
    return isinstance(device,dict) and set(device)==set(DEVICE_FIELDS) and isinstance(device.get("device_id"),str) and _DEVICE.fullmatch(device["device_id"]) is not None

class ProfileCatalog:
    """In-memory exact-version catalog of verified benign device profiles."""
    def __init__(self): self._profiles:dict[tuple[str,str],dict[str,Any]]={}
    def _validate(self,p:Any)->None:
        if not isinstance(p,dict) or set(p)!=set(PROFILE_FIELDS): _fail("invalid_profile")
        if not _ident(p["profile_id"]) or _FORBIDDEN_PATTERN.search(p["profile_id"]) or not isinstance(p["version"],str) or _SEMVER.fullmatch(p["version"]) is None or p["transport"] not in TRANSPORTS or p["status"] not in PROFILE_STATUS: _fail("invalid_profile")
        c=p["compatibility"]
        if not isinstance(c,dict) or set(c)!=set(COMPATIBILITY_FIELDS): _fail("invalid_profile")
        for field in COMPATIBILITY_FIELDS:
            values=c[field]
            if not isinstance(values,list) or not values or any(not isinstance(x,str) or not x or len(x)>128 for x in values) or len(set(values))!=len(values): _fail("invalid_profile")
        if any(x not in PLATFORMS for x in c["platforms"]): _fail("invalid_profile")
        evidence=p["evidence"]
        if not isinstance(evidence,list): _fail("invalid_profile")
        if p["status"]=="verified" and not evidence: _fail("missing_evidence")
        for e in evidence:
            if not isinstance(e,dict) or set(e)!=set(EVIDENCE_FIELDS) or e["kind"] not in EVIDENCE_KINDS or not isinstance(e["reference"],str) or not 1<=len(e["reference"])<=200 or guard.find_secrets(e["reference"]) or not isinstance(e["sha256"],str) or not re.fullmatch(r"[0-9a-f]{64}",e["sha256"]) or not isinstance(e["reviewed_by"],str) or not e["reviewed_by"].strip() or type(e["reviewed_at"]) not in (int,float) or e["reviewed_at"]<=0: _fail("invalid_profile")
        actions=p["actions"]
        if not isinstance(actions,list) or not actions: _fail("invalid_profile")
        seen=set()
        for a in actions:
            if not isinstance(a,dict) or set(a)!=set(ACTION_FIELDS): _fail("invalid_profile")
            name=a["action"]
            if a["safety"] not in SAFETY_CLASSES or isinstance(name,str) and _FORBIDDEN_PATTERN.search(name): _fail("unsafe_action")
            if not _ident(name) or name in seen or not _plain(a["label"]) or a["access"] not in ACCESS or a["kind"] not in VALUE_KINDS or a["kind"]=="trigger" and a["access"]!="write" or not isinstance(a["target"],str) or _TARGET.fullmatch(a["target"]) is None or ".." in a["target"] or any(ch in a["target"] for ch in "*+#"):_fail("invalid_profile")
            seen.add(name)
            if a["kind"]=="integer":
                if any(type(a[x]) is not int for x in ("minimum","maximum","step")) or a["minimum"]>=a["maximum"] or a["step"]<1:_fail("invalid_profile")
            elif any(a[x] is not None for x in ("minimum","maximum","step")): _fail("invalid_profile")
    def add(self,profile:Any)->dict[str,Any]:
        self._validate(profile); key=(profile["profile_id"],profile["version"])
        if key in self._profiles:_fail("duplicate_profile")
        self._profiles[key]=_copy(profile); return _copy(profile)
    def get(self,profile_id:str,version:str)->dict[str,Any]:
        try:return _copy(self._profiles[(profile_id,version)])
        except (KeyError,TypeError):_fail("unknown_profile")
    def require_verified(self,profile_id:str,version:str,device:Any)->dict[str,Any]:
        if not _device_valid(device):_fail("invalid_device")
        if device["ownership"] not in ("owned","authorized"):_fail("device_not_authorized")
        p=self.get(profile_id,version)
        if p["status"]!="verified":_fail("profile_not_verified")
        c=p["compatibility"]
        if (device["transport"]!=p["transport"] or device["model"] not in c["models"] or device["firmware"] not in c["firmware"] or device["platform"] not in c["platforms"]):_fail("incompatible_device")
        return p
    def revoke(self,profile_id:str,version:str)->None:
        key=(profile_id,version)
        if key not in self._profiles:_fail("unknown_profile")
        self._profiles[key]["status"]="revoked"

class WriteAuthority:
    """Instance-local write grants with exact scope, expiry, revocation and use limits."""
    def __init__(self,clock:Callable[[],float]=time.time):self.clock=clock;self._grants={}
    def grant(self,spec:Any)->dict[str,Any]:
        if not isinstance(spec,dict) or set(spec)!=set(GRANT_SPEC_FIELDS):_fail("invalid_grant")
        if not isinstance(spec.get("approved_by"),str) or not spec["approved_by"].strip():_fail("approval_required")
        acts=spec.get("actions")
        if (not isinstance(spec.get("device_id"),str) or _DEVICE.fullmatch(spec["device_id"]) is None or not _ident(spec.get("profile_id")) or not isinstance(spec.get("profile_version"),str) or _SEMVER.fullmatch(spec["profile_version"]) is None or not isinstance(acts,list) or not acts or any(not _ident(a) or _FORBIDDEN_PATTERN.search(a) for a in acts) or len(set(acts))!=len(acts) or type(spec.get("ttl_seconds")) is not int or not 1<=spec["ttl_seconds"]<=MAX_GRANT_TTL or type(spec.get("max_uses")) is not int or not 1<=spec["max_uses"]<=MAX_GRANT_USES):_fail("invalid_grant")
        now=self.clock(); gid="grant-"+uuid.uuid4().hex
        g={"grant_id":gid,"device_id":spec["device_id"],"profile_id":spec["profile_id"],"profile_version":spec["profile_version"],"actions":list(acts),"approved_by":spec["approved_by"].strip(),"max_uses":spec["max_uses"],"granted_at":now,"expires_at":now+spec["ttl_seconds"]}
        self._grants[gid]={"grant":_copy(g),"uses":0,"revoked":False};return _copy(g)
    def consume(self,grant_id:Any,device_id:str,profile_id:str,profile_version:str,action:str)->None:
        row=self._grants.get(grant_id) if isinstance(grant_id,str) else None
        if row is None:_fail("authorization_required")
        if row["revoked"]:_fail("authorization_revoked")
        g=row["grant"]
        if self.clock()>g["expires_at"]:_fail("authorization_expired")
        if (device_id,profile_id,profile_version)!=(g["device_id"],g["profile_id"],g["profile_version"]) or action not in g["actions"]:_fail("out_of_scope")
        if row["uses"]>=g["max_uses"]:_fail("authorization_exhausted")
        row["uses"]+=1
    def revoke(self,grant_id:str)->None:
        row=self._grants.get(grant_id)
        if row is None:_fail("authorization_required")
        row["revoked"]=True

def _safe_tree(value:Any)->None:
    if isinstance(value,dict):
        for k,v in value.items():
            if isinstance(k,str) and k.lower() in FORBIDDEN_KEYS:_fail("dynamic_code")
            _safe_tree(v)
    elif isinstance(value,list):
        for v in value:_safe_tree(v)
    elif isinstance(value,str):
        if _TEXT_BAD.search(value) or "{{" in value or "}}" in value or _FORBIDDEN_PATTERN.search(value):_fail("dynamic_code")

def _panel_shape(panel:Any)->None:
    if isinstance(panel,dict) and "allow_dynamic_code" in panel and panel.get("allow_dynamic_code") is not False:_fail("dynamic_code")
    _safe_tree(panel)
    if not isinstance(panel,dict) or set(panel)!=set(PANEL_FIELDS):_fail("invalid_panel")
    if panel["schema_version"]!=SCHEMA_VERSION or not _ident(panel["panel_id"]) or _FORBIDDEN_PATTERN.search(panel["panel_id"]) or not _plain(panel["title"]) or not isinstance(panel["device_id"],str) or _DEVICE.fullmatch(panel["device_id"]) is None:_fail("invalid_panel")
    if panel["allow_dynamic_code"] is not False:_fail("dynamic_code")
    if panel["require_verified_profile"] is not True or panel["require_write_confirmation"] is not True:_fail("invalid_panel")
    pref=panel["profile"]
    if not isinstance(pref,dict) or set(pref)!=set(PROFILE_REF_FIELDS) or not _ident(pref.get("profile_id")) or not isinstance(pref.get("version"),str) or _SEMVER.fullmatch(pref["version"]) is None:_fail("invalid_panel")
    ws=panel["widgets"]
    if not isinstance(ws,list) or not 1<=len(ws)<=MAX_WIDGETS:_fail("invalid_panel")
    ids=set()
    for w in ws:
        if not isinstance(w,dict) or "type" not in w:_fail("invalid_panel")
        if w["type"] not in WIDGETS:_fail("widget_not_allowed")
        expected=set(WIDGET_FIELDS)| (set(BOUND_FIELDS) if w["type"]=="slider_bounded" else set())
        if set(w)!=expected or not _ident(w.get("widget_id")) or _FORBIDDEN_PATTERN.search(w["widget_id"]) or w["widget_id"] in ids or not _ident(w.get("action")) or _FORBIDDEN_PATTERN.search(w["action"]) or not _plain(w.get("label")):_fail("invalid_panel")
        ids.add(w["widget_id"])
        if w["type"]=="slider_bounded" and (any(type(w[x]) is not int or not -1000000<=w[x]<=1000000 for x in BOUND_FIELDS) or w["step"]<1 or w["step"]>1000000):_fail("invalid_panel")

def validate_panel(panel:Any,catalog:ProfileCatalog,device:Any)->dict[str,Any]:
    _panel_shape(panel)
    p=catalog.require_verified(panel["profile"]["profile_id"],panel["profile"]["version"],device)
    if panel["device_id"]!=device["device_id"]:_fail("out_of_scope")
    actions={a["action"]:a for a in p["actions"]}
    for w in panel["widgets"]:
        a=actions.get(w["action"])
        if a is None:_fail("unknown_action")
        if (a["access"],a["kind"])!=WIDGET_RULES[w["type"]]:_fail("widget_mismatch")
        if w["type"]=="slider_bounded":
            if a["kind"]!="integer" or not (a["minimum"]<=w["minimum"]<w["maximum"]<=a["maximum"] and w["step"]%a["step"]==0 and (w["minimum"]-a["minimum"])%a["step"]==0 and (w["maximum"]-w["minimum"])%w["step"]==0):_fail("bounds_exceeded")
    return _copy(panel)

def _pairs(pairs):
    out={}
    for k,v in pairs:
        if k in out:raise ValueError
        out[k]=v
    return out
def _constant(value):raise ValueError
def parse_panel(text:str,catalog:ProfileCatalog,device:Any)->dict[str,Any]:
    if not isinstance(text,str) or len(text.encode("utf-8",errors="replace"))>MAX_PANEL_BYTES:_fail("invalid_panel")
    try:panel=json.loads(text,object_pairs_hook=_pairs,parse_constant=_constant)
    except (ValueError,TypeError,UnicodeError,RecursionError):_fail("invalid_panel")
    return validate_panel(panel,catalog,device)

def generate_panel(catalog:ProfileCatalog,device:Any,profile_id:str,profile_version:str,title:str)->dict[str,Any]:
    p=catalog.require_verified(profile_id,profile_version,device)
    if not _plain(title):_fail("dynamic_code")
    kinds={"read:boolean":"status_badge","read:integer":"metric_readout","write:boolean":"toggle_button","write:trigger":"action_button","write:integer":"slider_bounded"}
    widgets=[]
    for a in p["actions"]:
        typ=kinds[f'{a["access"]}:{a["kind"]}']; w={"widget_id":a["action"],"type":typ,"label":a["label"],"action":a["action"]}
        if typ=="slider_bounded":w.update({k:a[k] for k in BOUND_FIELDS})
        widgets.append(w)
    panel={"schema_version":SCHEMA_VERSION,"panel_id":"panel."+profile_id,"title":title,"device_id":device["device_id"],"profile":{"profile_id":profile_id,"version":profile_version},**PANEL_POLICY,"widgets":widgets}
    return validate_panel(panel,catalog,device)

def run_widget(panel:Any,widget_id:str,adapter:Any,catalog:ProfileCatalog,device:Any,value:Any=None,grant_id:Any=None,confirmed:Any=False)->dict[str,Any]:
    checked=validate_panel(panel,catalog,device)
    widget=next((w for w in checked["widgets"] if w["widget_id"]==widget_id),None)
    if widget is None:_fail("unknown_widget")
    profile=checked["profile"]
    if WIDGET_RULES[widget["type"]][0]=="read":
        if value is not None:_fail("invalid_value")
        return adapter.read(device,profile["profile_id"],profile["version"],widget["action"])
    if widget["type"]=="slider_bounded":
        if type(value) is not int or value<widget["minimum"] or value>widget["maximum"] or (value-widget["minimum"])%widget["step"]:_fail("invalid_value")
    return adapter.write(device,profile["profile_id"],profile["version"],widget["action"],value,grant_id=grant_id,confirmed=confirmed)
