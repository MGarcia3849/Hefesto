"""Offline parsers and authorized private-network inventory.

DiscoveryError.reason is one of REASONS: invalid_authorization, approval_required,
invalid_network, public_network, network_too_broad, network_not_local,
forbidden_mode, unknown_method, authorization_expired, out_of_scope,
invalid_record, invalid_registry, transport_failed, invalid_inventory,
unknown_device, state_invalid.
"""
from __future__ import annotations
import hashlib, ipaddress, json, os, re, tempfile, time
from pathlib import Path
from typing import Any, Callable, Protocol, runtime_checkable
from hefesto import connect, guard
from hefesto.util import HefestoError

METHODS=("mdns","ssdp","announced_service","neighbor_table")
FORBIDDEN_MODES=("port_scan","aggressive","stealth","brute_force","auth_bypass","arp_spoof")
OWNERSHIP=("owned","authorized")
ALLOWED_NETWORKS=("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16","169.254.0.0/16","fc00::/7","fe80::/10")
MIN_PREFIX={4:16,6:64}; MAX_TTL=86400
EVIDENCE_SOURCES={"ip_address":"network","mac_address":"network","oui_vendor":"oui","mdns_service":"mdns","mdns_model":"mdns","mdns_vendor":"mdns","ssdp_device_type":"ssdp","ssdp_server":"ssdp","announced_service":"announced","announced_model":"announced"}
EVIDENCE_WEIGHTS={"ip_address":0,"mac_address":5,"oui_vendor":15,"mdns_service":25,"mdns_model":35,"mdns_vendor":10,"ssdp_device_type":25,"ssdp_server":10,"announced_service":15,"announced_model":25}
MODEL_KINDS=("mdns_model","announced_model"); IDENTITY_SOURCES=("mdns","ssdp","announced"); LEVELS=("low","medium","high")
MEDIUM_THRESHOLD=40; HIGH_THRESHOLD=70; MIN_IDENTITY_SOURCES=2; MAX_SCORE=95; CERTAINTY_POSSIBLE=False
TXT_ALLOWLIST={"mdns_model":("model","md","ty"),"mdns_vendor":("manufacturer","usb_mfg")}
MAX_VALUE_LENGTH=128; MAX_RECORD_BYTES=4096
REASONS=("invalid_authorization","approval_required","invalid_network","public_network","network_too_broad","network_not_local","forbidden_mode","unknown_method","authorization_expired","out_of_scope","invalid_record","invalid_registry","transport_failed","invalid_inventory","unknown_device","state_invalid")
TOOL_ID="devices.discovery"
AUTHORIZATION_SPEC_FIELDS=("cidr","ownership","approved_by","ttl_seconds","methods")
AUTHORIZATION_FIELDS=("authorization_id","cidr","ownership","approved_by","methods","granted_at","expires_at")
MDNS_FIELDS=("service_type","instance","host","addresses","port","txt"); SSDP_FIELDS=("address","payload")
ANNOUNCED_FIELDS=("address","service","port","model"); NEIGHBOR_FIELDS=("address","mac")
OBSERVATION_FIELDS=("method","addresses","mac","evidence"); EVIDENCE_FIELDS=("kind","source","value")
ASSESSMENT_FIELDS=("level","score","sources","vendor","model","conflicts","certain")
DEVICE_FIELDS=("device_id","addresses","mac","evidence","assessment","first_seen","last_seen")
DISCOVERY_FIELDS=("authorization_id","cidr","observed_at","devices","rejected"); EXPORT_FIELDS=("schema_version","generated_at","devices")

class DiscoveryError(HefestoError):
    def __init__(self, reason: str):
        self.reason=reason if reason in REASONS else "invalid_record"
        super().__init__(f"Device discovery: {self.reason}.")
def _fail(reason): raise DiscoveryError(reason)
@runtime_checkable
class DiscoveryTransport(Protocol):
    def query(self, method: str, cidr: str) -> Any: ...

def _net(value):
    try:
        if not isinstance(value,str): raise ValueError
        return ipaddress.ip_network(value,strict=True)
    except (ValueError,TypeError): _fail("invalid_network")
def _allowed(net):
    return any(net.version==ipaddress.ip_network(x).version and net.subnet_of(ipaddress.ip_network(x)) for x in ALLOWED_NETWORKS)
def _auth(data):
    try:
        if not isinstance(data,dict) or set(data)!=set(AUTHORIZATION_FIELDS): _fail("invalid_authorization")
        body={k:data[k] for k in AUTHORIZATION_FIELDS if k!="authorization_id"}
        digest=hashlib.sha256(json.dumps(body,sort_keys=True,separators=(",",":"),ensure_ascii=False).encode()).hexdigest()[:24]
        if data["authorization_id"]!="auth-"+digest: _fail("invalid_authorization")
        if data["ownership"] not in OWNERSHIP or not isinstance(data["approved_by"],str) or not data["approved_by"].strip(): _fail("invalid_authorization")
        net=_net(data["cidr"])
        if not _allowed(net): _fail("public_network")
        if net.prefixlen<MIN_PREFIX[net.version]: _fail("network_too_broad")
        if not isinstance(data["methods"],list) or not data["methods"] or len(set(data["methods"]))!=len(data["methods"]): _fail("invalid_authorization")
        for m in data["methods"]:
            if m in FORBIDDEN_MODES: _fail("forbidden_mode")
            if m not in METHODS: _fail("unknown_method")
        if type(data["granted_at"]) not in (int,float) or type(data["expires_at"]) not in (int,float) or data["expires_at"]<=data["granted_at"]: _fail("invalid_authorization")
        return data
    except DiscoveryError: raise
    except Exception: _fail("invalid_authorization")
def authorize_network(spec: dict[str,Any], local_networks: list[str], clock: Callable[[],float]=time.time)->dict[str,Any]:
    if not isinstance(spec,dict) or set(spec)!=set(AUTHORIZATION_SPEC_FIELDS): _fail("invalid_authorization")
    ttl=spec.get("ttl_seconds")
    if type(ttl) is not int or not 1<=ttl<=MAX_TTL: _fail("invalid_authorization")
    if spec.get("ownership") not in OWNERSHIP or not isinstance(spec.get("approved_by"),str) or not spec["approved_by"].strip(): _fail("approval_required")
    net=_net(spec.get("cidr"))
    if not _allowed(net): _fail("public_network")
    if net.prefixlen<MIN_PREFIX[net.version]: _fail("network_too_broad")
    if not any(net.version==(local:=_net(x)).version and net.subnet_of(local) for x in local_networks): _fail("network_not_local")
    methods=spec.get("methods")
    if not isinstance(methods,list) or not methods or any(not isinstance(m,str) for m in methods) or len(set(methods))!=len(methods): _fail("invalid_authorization")
    for m in methods:
        if m in FORBIDDEN_MODES: _fail("forbidden_mode")
        if m not in METHODS: _fail("unknown_method")
    now=clock(); body={"cidr":str(net),"ownership":spec["ownership"],"approved_by":spec["approved_by"].strip(),"methods":list(methods),"granted_at":now,"expires_at":now+ttl}
    digest=hashlib.sha256(json.dumps(body,sort_keys=True,separators=(",",":"),ensure_ascii=False).encode()).hexdigest()[:24]
    return {"authorization_id":"auth-"+digest,**body}
def check_scope(authorization:dict[str,Any], address:str, method:str, clock:Callable[[],float]=time.time)->str:
    a=_auth(authorization)
    if clock()>a["expires_at"]: _fail("authorization_expired")
    if method in FORBIDDEN_MODES: _fail("forbidden_mode")
    if method not in METHODS: _fail("unknown_method")
    try: ip=ipaddress.ip_address(address)
    except (ValueError,TypeError): _fail("out_of_scope")
    if method not in a["methods"] or ip not in ipaddress.ip_network(a["cidr"]): _fail("out_of_scope")
    return str(ip)
def _clean(v):
    v="".join(c for c in v if c>=" " and c!="\x7f").strip()[:MAX_VALUE_LENGTH]
    return None if not v or guard.find_secrets(v) else v
def _ip(v):
    try: return str(ipaddress.ip_address(v))
    except (ValueError,TypeError): _fail("invalid_record")
def _mac(v):
    if not isinstance(v,str) or not re.fullmatch(r"(?i)(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}",v): _fail("invalid_record")
    return v.replace("-",":").lower()
def _ev(kind,value):
    value=_clean(value)
    return {"kind":kind,"source":EVIDENCE_SOURCES[kind],"value":value} if value is not None else None
def _obs(method,addresses,mac,evidence):
    for a in addresses:
        e=_ev("ip_address",a)
        if e and e not in evidence: evidence.append(e)
    return {"method":method,"addresses":addresses,"mac":mac,"evidence":evidence}
def parse_mdns(record:dict[str,Any])->dict[str,Any]:
    try:
        if not isinstance(record,dict) or set(record)!=set(MDNS_FIELDS): raise ValueError
        st,adds,port,txt=(record[x] for x in ("service_type","addresses","port","txt"))
        if not isinstance(st,str) or not re.fullmatch(r"_[a-z0-9-]+\._(?:tcp|udp)\.local\.",st,re.I): raise ValueError
        if not isinstance(adds,list) or not adds or type(port)is not int or not 1<=port<=65535 or not isinstance(txt,dict): raise ValueError
        if any(not isinstance(k,str) or not isinstance(v,str) for k,v in txt.items()): raise ValueError
        addresses=sorted(set(_ip(a) for a in adds),key=lambda x:(ipaddress.ip_address(x).version,int(ipaddress.ip_address(x))))
        ev=[_ev("mdns_service",st)]
        for kind,keys in TXT_ALLOWLIST.items():
            vals=sorted(v for k,v in txt.items() if k.casefold() in keys)
            if vals and (e:=_ev(kind,vals[0])): ev.append(e)
        return _obs("mdns",addresses,None,[e for e in ev if e])
    except DiscoveryError: raise
    except Exception: _fail("invalid_record")
def parse_ssdp(record:dict[str,Any])->dict[str,Any]:
    try:
        if not isinstance(record,dict) or set(record)!=set(SSDP_FIELDS): raise ValueError
        addr=_ip(record["address"]); payload=record["payload"]
        if not isinstance(payload,str) or len(payload.encode())>MAX_RECORD_BYTES: raise ValueError
        lines=payload.replace("\r\n","\n").split("\n")
        if lines[0] not in ("HTTP/1.1 200 OK","NOTIFY * HTTP/1.1"): raise ValueError
        h={}
        for line in lines[1:]:
            if not line: continue
            if ":" not in line: raise ValueError
            k,v=line.split(":",1); h[k.strip().casefold()]=v.strip()
        typ=h.get("st") or h.get("nt")
        if not typ: raise ValueError
        ev=[]
        if typ and not typ.casefold().startswith("uuid:") and (e:=_ev("ssdp_device_type",typ)): ev.append(e)
        if h.get("server") and (e:=_ev("ssdp_server",h["server"])): ev.append(e)
        return _obs("ssdp",[addr],None,ev)
    except DiscoveryError: raise
    except Exception: _fail("invalid_record")
def parse_announced_service(record:dict[str,Any])->dict[str,Any]:
    try:
        if not isinstance(record,dict) or set(record)!=set(ANNOUNCED_FIELDS): raise ValueError
        addr=_ip(record["address"]); service=record["service"]; port=record["port"]; model=record["model"]
        if not isinstance(service,str) or not connect.IDENT_RE.fullmatch(service) or type(port)is not int or not 1<=port<=65535 or (model is not None and not isinstance(model,str)): raise ValueError
        ev=[e for k,v in (("announced_service",service),("announced_model",model)) if v is not None and (e:=_ev(k,v))]
        return _obs("announced_service",[addr],None,ev)
    except DiscoveryError: raise
    except Exception: _fail("invalid_record")
def parse_neighbor(record:dict[str,Any])->dict[str,Any]:
    try:
        if not isinstance(record,dict) or set(record)!=set(NEIGHBOR_FIELDS): raise ValueError
        addr=_ip(record["address"]); mac=_mac(record["mac"]); e=_ev("mac_address",mac)
        return _obs("neighbor_table",[addr],mac,[e] if e else [])
    except DiscoveryError: raise
    except Exception: _fail("invalid_record")
def parse_oui(text:str)->dict[str,str]:
    if not isinstance(text,str): _fail("invalid_registry")
    out={}
    for line in text.splitlines():
        m=re.match(r"^\s*([0-9A-Fa-f]{2})[:-]?([0-9A-Fa-f]{2})[:-]?([0-9A-Fa-f]{2})\s+\((?:hex|base 16)\)\s+(.+?)\s*$",line,re.I)
        if m and (v:=_clean(m.group(4))): out["".join(m.group(i) for i in (1,2,3)).lower()]=v
    if not out: _fail("invalid_registry")
    return dict(sorted(out.items()))
def lookup_vendor(mac:str,registry:dict[str,str])->str|None:
    m=_mac(mac); raw=bytes.fromhex(m.replace(":",""))
    return None if raw[0]&3 else registry.get(m.replace(":","")[:6])
def assess(evidence:list[dict[str,str]])->dict[str,Any]:
    if not isinstance(evidence,list): _fail("invalid_record")
    seen={}; kinds=set()
    for e in evidence:
        if not isinstance(e,dict) or set(e)!=set(EVIDENCE_FIELDS): _fail("invalid_record")
        k,s,v=e["kind"],e["source"],e["value"]
        if k not in EVIDENCE_SOURCES or s!=EVIDENCE_SOURCES[k] or not isinstance(v,str) or not v or len(v)>MAX_VALUE_LENGTH or _clean(v)!=v: _fail("invalid_record")
        kinds.add(k); seen.setdefault(k,set()).add(v)
    score=min(MAX_SCORE,sum(EVIDENCE_WEIGHTS[k] for k in kinds)); sources=sorted({EVIDENCE_SOURCES[k] for k in kinds})
    identities=len(set(sources)&set(IDENTITY_SOURCES))
    models={v.casefold():v for k in MODEL_KINDS for v in seen.get(k,())}; conflicts=["model"] if len(models)>1 else []
    level="high" if score>=HIGH_THRESHOLD and identities>=MIN_IDENTITY_SOURCES else "medium" if score>=MEDIUM_THRESHOLD and identities else "low"
    if conflicts: level="low"
    vendor=next((sorted(seen[k])[0] for k in ("mdns_vendor","oui_vendor") if seen.get(k)),None)
    return {"level":level,"score":score,"sources":sources,"vendor":vendor,"model":next(iter(models.values())) if len(models)==1 else None,"conflicts":conflicts,"certain":False}
def _parse(method,record):
    return {"mdns":parse_mdns,"ssdp":parse_ssdp,"announced_service":parse_announced_service,"neighbor_table":parse_neighbor}[method](record)
def _id(mac,addresses):
    return "dev-"+hashlib.sha256(("mac:"+mac if mac else "ip:"+addresses[0]).encode()).hexdigest()[:16]
def _addrsort(values): return sorted(values,key=lambda x:(ipaddress.ip_address(x).version,int(ipaddress.ip_address(x))))
def _device(addresses,evidence,mac,now,first=None,did=None):
    return {"device_id":did or _id(mac,_addrsort(addresses)),"addresses":_addrsort(addresses),"mac":mac,"evidence":sorted(evidence,key=lambda e:(e["kind"],e["source"],e["value"])),"assessment":assess(evidence),"first_seen":now if first is None else first,"last_seen":now}
def discover(authorization:dict[str,Any],transport:DiscoveryTransport,oui:dict[str,str]|None=None,clock:Callable[[],float]=time.time)->dict[str,Any]:
    a=_auth(authorization)
    if clock()>a["expires_at"]: _fail("authorization_expired")
    net=ipaddress.ip_network(a["cidr"]); now=clock(); groups={}; rejected=[]
    for method in sorted(a["methods"]):
        try: records=iter(transport.query(method,a["cidr"]))
        except Exception: rejected.append({"method":method,"reason":"transport_failed"}); continue
        while True:
            try: record=next(records)
            except StopIteration: break
            except Exception: rejected.append({"method":method,"reason":"transport_failed"}); break
            try: obs=_parse(method,record)
            except DiscoveryError: rejected.append({"method":method,"reason":"invalid_record"}); continue
            adds=[x for x in obs["addresses"] if ipaddress.ip_address(x) in net]
            if not adds: rejected.append({"method":method,"reason":"out_of_scope"}); continue
            mac=obs["mac"]
            if mac and oui:
                vendor=lookup_vendor(mac,oui); ev=_ev("oui_vendor",vendor) if vendor else None
                if ev: obs["evidence"].append(ev)
            obs["evidence"]=[e for e in obs["evidence"] if e["kind"]!="ip_address" or e["value"] in adds]
            for addr in adds:
                key="mac:"+mac if mac else "ip:"+addr
                row=groups.setdefault(key,{"addresses":set(),"evidence":{},"mac":mac}); row["addresses"].add(addr)
                for e in obs["evidence"]: row["evidence"][tuple(e.values())]=e
    # An address-only observation can join a MAC identity only when exactly one
    # MAC was observed at that address. Never merge distinct MACs by IP alone.
    mac_at={}
    for row in groups.values():
        if row["mac"]:
            for addr in row["addresses"]: mac_at.setdefault(addr,set()).add(row["mac"])
    for key,row in list(groups.items()):
        if row["mac"]: continue
        candidates={m for addr in row["addresses"] for m in mac_at.get(addr,set())}
        if len(candidates)==1:
            target=groups.get("mac:"+next(iter(candidates)))
            if target:
                target["addresses"].update(row["addresses"]); target["evidence"].update(row["evidence"]); del groups[key]
    devices=[_device(row["addresses"],list(row["evidence"].values()),row["mac"],now) for row in groups.values()]
    devices.sort(key=lambda d:d["device_id"])
    return {"authorization_id":a["authorization_id"],"cidr":a["cidr"],"observed_at":now,"devices":devices,"rejected":sorted(rejected,key=lambda r:(r["method"],r["reason"]))}

class Inventory:
    def __init__(self,directory:str|Path,clock:Callable[[],float]=time.time):
        self.directory=Path(directory); self.path=self.directory/"inventory.json"; self.clock=clock
    def _valid_device(self,d):
        if not isinstance(d,dict) or set(d)!=set(DEVICE_FIELDS) or not isinstance(d["device_id"],str) or not re.fullmatch(r"dev-[0-9a-f]{16}",d["device_id"]): raise ValueError
        if not isinstance(d["addresses"],list) or not d["addresses"]: raise ValueError
        for a in d["addresses"]:
            ip=ipaddress.ip_address(a)
            if not _allowed(ipaddress.ip_network(f"{ip}/{ip.max_prefixlen}")): raise ValueError
        if d["mac"] is not None: _mac(d["mac"])
        assess(d["evidence"])
    def _read(self):
        if not self.path.exists(): return {"devices":[]}
        try:
            d=json.loads(self.path.read_text(encoding="utf-8"),parse_constant=lambda _:(_ for _ in ()).throw(ValueError()))
            if not isinstance(d,dict) or set(d)!={"devices"} or not isinstance(d["devices"],list): raise ValueError
            for item in d["devices"]: self._valid_device(item)
            return d
        except Exception as exc: raise DiscoveryError("state_invalid") from exc
    def _write(self,data):
        self.directory.mkdir(parents=True,exist_ok=True); fd,name=tempfile.mkstemp(prefix=".inventory-",dir=self.directory)
        try:
            if os.name!="nt": os.chmod(name,0o600)
            with os.fdopen(fd,"w",encoding="utf-8") as f:
                json.dump(data,f,sort_keys=True,separators=(",",":"),ensure_ascii=False,allow_nan=False); f.flush(); os.fsync(f.fileno())
            os.replace(name,self.path)
            if os.name!="nt": os.chmod(self.path,0o600)
        finally:
            try: os.unlink(name)
            except FileNotFoundError: pass
    def merge(self,result:dict[str,Any])->list[dict[str,Any]]:
        try:
            if not isinstance(result,dict) or set(result)!=set(DISCOVERY_FIELDS) or not isinstance(result["devices"],list): raise ValueError
            net=_net(result["cidr"])
            if not _allowed(net) or net.prefixlen<MIN_PREFIX[net.version]: raise ValueError
            for d in result["devices"]:
                self._valid_device(d)
                if any(ipaddress.ip_address(x) not in net for x in d["addresses"]): raise ValueError
                if guard.find_secrets(json.dumps(d,ensure_ascii=False)): raise ValueError
        except DiscoveryError as exc: raise DiscoveryError("invalid_inventory") from exc
        except Exception as exc: raise DiscoveryError("invalid_inventory") from exc
        data=self._read(); current={d["device_id"]:d for d in data["devices"]}; now=result["observed_at"]
        for d in result["devices"]:
            old=current.get(d["device_id"]); ev={tuple(x.values()):x for x in (old["evidence"] if old else [])}; ev.update({tuple(x.values()):x for x in d["evidence"]})
            current[d["device_id"]]=_device(set(d["addresses"]),list(ev.values()),d["mac"],now,old["first_seen"] if old else d["first_seen"],d["device_id"])
        devices=sorted(current.values(),key=lambda x:x["device_id"]); self._write({"devices":devices})
        return json.loads(json.dumps(devices))
    def devices(self)->list[dict[str,Any]]: return json.loads(json.dumps(self._read()["devices"]))
    def device(self,device_id:str)->dict[str,Any]:
        for d in self._read()["devices"]:
            if d["device_id"]==device_id: return json.loads(json.dumps(d))
        _fail("unknown_device")
    def remove(self,device_id:str)->None:
        data=self._read(); rows=[d for d in data["devices"] if d["device_id"]!=device_id]
        if len(rows)==len(data["devices"]): _fail("unknown_device")
        self._write({"devices":rows})
    def export(self)->dict[str,Any]: return {"schema_version":"0.1.0","generated_at":self.clock(),"devices":self.devices()}

def tool_manifest()->dict[str,Any]:
    return {"schema_version":"0.1.0","id":TOOL_ID,"version":"0.1.0","description":"Descubre dispositivos anunciados en una red local autorizada y actualiza su inventario.","spdx_license":"MIT","platforms":["windows","linux"],"dependencies":[],"inputs":[{"name":"authorization","type":"object","required":True,"description":"Autorización de red vigente."}],"outputs":[{"name":"inventory","type":"object","required":True,"description":"Inventario con evidencias."}],"network_requirements":{"mode":"local","hosts":[]},"hardware_requirements":{"min_ram_mb":64,"min_disk_mb":1,"gpu":"none","devices":[]},"effects":["network_egress","filesystem_write"],"permissions":[{"scope":"network.connect","target":"lan.authorized"},{"scope":"filesystem.write","target":"workspace"}],"resource_limits":{"timeout_seconds":60,"max_memory_mb":128,"max_output_bytes":1048576,"max_processes":1},"risk_level":"medium","cancellation":{"mode":"cooperative","grace_seconds":5},"verification":{"method":"contract_test","reference":"tests/test_device_discovery.py"},"allows_arbitrary_shell":False}
def register_tool(registry:Any)->dict[str,Any]: return registry.register(tool_manifest())
