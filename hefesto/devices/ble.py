"""Injected BLE operations for verified, benign device profiles."""
from __future__ import annotations

import importlib.util
import time
from typing import Any, Callable, Protocol, runtime_checkable

from hefesto.devices.panels import DeviceControlError, ProfileCatalog, WriteAuthority, _fail, RESULT_FIELDS

TRANSPORT="ble"
PERMISSION="bluetooth.connect"
BACKEND="bleak"
FORBIDDEN_OPERATIONS=("pair","unpair","bond","sniff","scan_all","capture")

@runtime_checkable
class BleTransport(Protocol):
    def read(self,device_id:str,target:str)->Any: ...
    def write(self,device_id:str,target:str,value:Any)->None: ...

@runtime_checkable
class PermissionBroker(Protocol):
    def request(self,permission:str,purpose:str)->bool: ...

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
    kind=a["kind"]
    if kind=="boolean" and type(value) is not bool:_fail("invalid_value")
    if kind=="integer" and (type(value) is not int or value<a["minimum"] or value>a["maximum"] or (value-a["minimum"])%a["step"]):_fail("invalid_value")
    if kind=="trigger" and value is not None:_fail("invalid_value")
def _reading(a:dict[str,Any],value:Any)->None:
    if a["kind"]=="boolean" and type(value) is not bool:_fail("invalid_reading")
    if a["kind"]=="integer" and (type(value) is not int or value<a["minimum"] or value>a["maximum"] or (value-a["minimum"])%a["step"]):_fail("invalid_reading")
    if a["kind"]=="trigger":_fail("invalid_reading")

class BleAdapter:
    def __init__(self,catalog:ProfileCatalog,authority:WriteAuthority,transport:BleTransport,permissions:PermissionBroker,clock:Callable[[],float]=time.time):
        self.catalog=catalog;self.authority=authority;self.transport=transport;self.permissions=permissions;self.clock=clock
    def _profile(self,device,profile_id,profile_version):
        profile=self.catalog.require_verified(profile_id,profile_version,device)
        if device["transport"]!=TRANSPORT:_fail("incompatible_device")
        return profile
    def _permission(self,purpose):
        try: allowed=self.permissions.request(PERMISSION,purpose)
        except Exception: _fail("permission_denied")
        if allowed is not True:_fail("permission_denied")
    def _result(self,device,profile_id,version,action,access,value):
        return {"device_id":device["device_id"],"profile_id":profile_id,"profile_version":version,"action":action,"access":access,"value":value,"observed_at":self.clock()}
    def read(self,device:dict[str,Any],profile_id:str,profile_version:str,action:str)->dict[str,Any]:
        p=self._profile(device,profile_id,profile_version);a=_action(p,action,"read")
        self._permission("read:"+action)
        try:value=self.transport.read(device["device_id"],a["target"])
        except Exception:raise DeviceControlError("transport_failed") from None
        _reading(a,value)
        return self._result(device,profile_id,profile_version,action,"read",value)
    def write(self,device:dict[str,Any],profile_id:str,profile_version:str,action:str,value:Any,grant_id:Any=None,confirmed:Any=False)->dict[str,Any]:
        p=self._profile(device,profile_id,profile_version);a=_action(p,action,"write");_valid_value(a,value)
        if confirmed is not True:_fail("confirmation_required")
        self.authority.consume(grant_id,device["device_id"],profile_id,profile_version,action)
        self._permission("write:"+action)
        try:self.transport.write(device["device_id"],a["target"],value)
        except Exception:raise DeviceControlError("transport_failed") from None
        return self._result(device,profile_id,profile_version,action,"write",value)
