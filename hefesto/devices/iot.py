"""Injected local USB/NFC and encrypted local IoT operations."""
from __future__ import annotations

import importlib.util
import ipaddress
import re
import time
from typing import Any, Callable, Protocol, runtime_checkable
from urllib.parse import urlsplit

from hefesto.devices import discovery
from hefesto.devices.panels import DeviceControlError, ProfileCatalog, WriteAuthority, _fail

IOT_TRANSPORTS=("usb","nfc","mqtt","official_api")
NETWORK_SCHEMES={"mqtt":"mqtts","official_api":"https"}
LOOPBACK_NETWORKS=("127.0.0.0/8","::1/128")
LOCAL_SUFFIX=".local"
CONNECTION_FIELDS=("transport","endpoint","secret_ref")
SECRET_REF_PATTERN=r"secret://[a-z][a-z0-9]*([._-][a-z0-9]+)*"
CREDENTIAL_KEYS=("password","passwd","token","api_key","access_token","client_secret","username","private_key")
BACKEND="paho"
_SECRET=re.compile(SECRET_REF_PATTERN+r"\Z")
_DEVICE=re.compile(r"dev-[0-9a-f]{16}\Z")

@runtime_checkable
class IotTransport(Protocol):
    def read(self,device_id:str,target:str,endpoint:str|None,credential:str|None)->Any: ...
    def write(self,device_id:str,target:str,value:Any,endpoint:str|None,credential:str|None)->None: ...

@runtime_checkable
class SecretResolver(Protocol):
    def resolve(self,secret_ref:str)->str: ...

def backend_status(find_spec:Callable[[str],Any]=importlib.util.find_spec)->dict[str,Any]:
    try: available=find_spec(BACKEND) is not None
    except ImportError: available=False
    return {"backend":BACKEND,"available":available}

def _action(profile:dict[str,Any],name:str,access:str)->dict[str,Any]:
    found=next((a for a in profile["actions"] if a["action"]==name),None)
    if found is None:_fail("unknown_action")
    if found["access"]!=access:_fail("not_readable" if access=="read" else "not_writable")
    return found
def _valid_value(a:dict[str,Any],value:Any)->None:
    if a["kind"]=="boolean" and type(value) is not bool:_fail("invalid_value")
    if a["kind"]=="integer" and (type(value) is not int or value<a["minimum"] or value>a["maximum"] or (value-a["minimum"])%a["step"]):_fail("invalid_value")
    if a["kind"]=="trigger" and value is not None:_fail("invalid_value")
def _reading(a:dict[str,Any],value:Any)->None:
    if a["kind"]=="boolean" and type(value) is not bool:_fail("invalid_reading")
    if a["kind"]=="integer" and (type(value) is not int or value<a["minimum"] or value>a["maximum"] or (value-a["minimum"])%a["step"]):_fail("invalid_reading")
    if a["kind"]=="trigger":_fail("invalid_reading")
def _host_local(host:str)->bool:
    try:
        ip=ipaddress.ip_address(host)
        return any(ip in ipaddress.ip_network(n) for n in (*discovery.ALLOWED_NETWORKS,*LOOPBACK_NETWORKS))
    except ValueError:
        return host.lower().endswith(LOCAL_SUFFIX) and len(host)>len(LOCAL_SUFFIX) and not host.endswith(".local.")

class IotAdapter:
    def __init__(self,catalog:ProfileCatalog,authority:WriteAuthority,transports:dict[str,IotTransport],secrets:SecretResolver,clock:Callable[[],float]=time.time):
        self.catalog=catalog;self.authority=authority;self.transports=dict(transports);self.secrets=secrets;self.clock=clock;self._connections={}
    def register(self,device_id:str,connection:Any)->dict[str,Any]:
        if isinstance(connection,dict):
            if any(k in connection for k in CREDENTIAL_KEYS):_fail("plaintext_credentials")
            raw=connection.get("endpoint")
            if isinstance(raw,str):
                try:
                    if urlsplit(raw).username is not None or urlsplit(raw).password is not None:_fail("plaintext_credentials")
                except ValueError:pass
        if not isinstance(device_id,str) or _DEVICE.fullmatch(device_id) is None or not isinstance(connection,dict) or set(connection)!=set(CONNECTION_FIELDS) or connection.get("transport") not in IOT_TRANSPORTS:_fail("invalid_connection")
        transport=connection["transport"];endpoint=connection["endpoint"];secret=connection["secret_ref"]
        if secret is not None and (not isinstance(secret,str) or _SECRET.fullmatch(secret) is None):_fail("invalid_secret_ref")
        if transport in ("usb","nfc"):
            if endpoint is not None:_fail("invalid_endpoint")
        else:
            scheme=NETWORK_SCHEMES[transport]
            if not isinstance(endpoint,str):_fail("invalid_endpoint")
            try: parts=urlsplit(endpoint);port=parts.port
            except ValueError:_fail("invalid_endpoint")
            if (parts.scheme!=scheme or not parts.hostname or parts.username is not None or parts.password is not None or parts.query or parts.fragment or not _host_local(parts.hostname) or port is not None and not 1<=port<=65535):_fail("invalid_endpoint")
        stored={"transport":transport,"endpoint":endpoint,"secret_ref":secret}
        self._connections[device_id]=stored
        return dict(stored)
    def _resources(self,device):
        connection=self._connections.get(device["device_id"])
        if connection is None or connection["transport"]!=device["transport"]:_fail("invalid_connection")
        transport=self.transports.get(connection["transport"])
        if transport is None:_fail("transport_unavailable")
        return connection,transport
    def _credential(self,ref):
        if ref is None:return None
        try:value=self.secrets.resolve(ref)
        except Exception:raise DeviceControlError("secret_unavailable") from None
        if not isinstance(value,str) or not value:_fail("secret_unavailable")
        return value
    def _profile(self,device,profile_id,profile_version):
        p=self.catalog.require_verified(profile_id,profile_version,device)
        if device["transport"] not in IOT_TRANSPORTS:_fail("incompatible_device")
        return p
    def _result(self,device,profile_id,version,action,access,value):
        return {"device_id":device["device_id"],"profile_id":profile_id,"profile_version":version,"action":action,"access":access,"value":value,"observed_at":self.clock()}
    def read(self,device:dict[str,Any],profile_id:str,profile_version:str,action:str)->dict[str,Any]:
        p=self._profile(device,profile_id,profile_version);a=_action(p,action,"read");conn,transport=self._resources(device);credential=self._credential(conn["secret_ref"])
        try:value=transport.read(device["device_id"],a["target"],conn["endpoint"],credential)
        except Exception:raise DeviceControlError("transport_failed") from None
        _reading(a,value)
        return self._result(device,profile_id,profile_version,action,"read",value)
    def write(self,device:dict[str,Any],profile_id:str,profile_version:str,action:str,value:Any,grant_id:Any=None,confirmed:Any=False)->dict[str,Any]:
        p=self._profile(device,profile_id,profile_version);a=_action(p,action,"write");_valid_value(a,value)
        if confirmed is not True:_fail("confirmation_required")
        conn,transport=self._resources(device)
        self.authority.consume(grant_id,device["device_id"],profile_id,profile_version,action)
        credential=self._credential(conn["secret_ref"])
        try:transport.write(device["device_id"],a["target"],value,conn["endpoint"],credential)
        except Exception:raise DeviceControlError("transport_failed") from None
        return self._result(device,profile_id,profile_version,action,"write",value)
