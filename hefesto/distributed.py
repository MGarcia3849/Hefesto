"""Durable, transport-independent distributed job coordination."""
from __future__ import annotations

import copy
import json
import os
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from . import connect, util
from .core.interfaces import JOB_STATES

LEASE_TTL = 60
MAX_AUTO_ATTEMPTS = 3
STATES = JOB_STATES + ("needs_reconciliation",)
DECISIONS = ("applied", "retry", "abandon")
DATA_POLICIES = ("origin_only", "private", "cloud_allowed")
NODE_KINDS = ("pc", "mobile", "cloud")
WORKLOAD_PREFERENCE = {"proximity": "mobile", "heavy_analysis": "pc", "build": "pc", "inference": "cloud", "generic": None}
MIN_BATTERY = 20
MAX_TEMPERATURE_C = {"pc": 85, "mobile": 42}
MAX_LOAD = .95
NODE_REJECTIONS = ("offline", "data_policy", "capabilities", "platform", "ram", "cpu", "gpu", "storage", "latency", "cost", "load", "battery", "temperature")
REASONS = ("invalid_requirements", "invalid_node", "invalid_job", "invalid_lease", "invalid_result", "invalid_checkpoint", "invalid_decision", "invalid_transfer", "unknown_job", "not_owner", "job_not_assignable", "job_not_transferable", "job_not_reconcilable", "needs_reconciliation", "no_eligible_executor", "project_locked", "lease_mismatch", "lease_expired", "lease_active", "stale_fencing", "result_conflict", "idempotency_conflict", "observation_mismatch", "ambiguous_result", "approval_required", "state_invalid")
DELIVERY = "at-least-once"
EXACTLY_ONCE_EXTERNAL_EFFECTS = False
JOB_FIELDS = ("project", "tool", "idempotency_key", "idempotent", "writes", "inputs", "requirements")
RECORD_FIELDS = JOB_FIELDS + ("job_id", "origin_id", "owner_id", "state", "attempts", "fencing_token", "lease", "checkpoint", "output", "reason")
NODE_FIELDS = ("node_id", "kind", "online", "capabilities", "platform", "ram_mb", "cpu_cores", "gpu", "storage_mb", "latency_ms", "load", "battery", "charging", "temperature_c", "cost")
LEASE_FIELDS = ("job_id", "lease_id", "origin_id", "owner_id", "executor_id", "fencing_token", "issued_at", "expires_at", "attempt", "project", "tool", "idempotency_key", "idempotent", "writes", "inputs", "checkpoint", "approval")
RESULT_FIELDS = ("job_id", "lease_id", "owner_id", "executor_id", "project", "idempotency_key", "fencing_token", "status", "output", "deduplicated")
OBSERVATION_FIELDS = ("executor_id", "owner_id", "project", "idempotency_key", "state", "output")
TRANSFER_FIELDS = ("job_id", "origin_id", "previous_owner_id", "new_owner_id", "approved_by", "fencing_token", "attempts", "checkpoint", "approval", "spec")
_BAD = connect.SHELL_KEYS | {"memory", "credential", "credentials", "token", "secret", "password"}
_lock = threading.RLock()

class DistributedError(util.HefestoError):
    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(f"Hefesto distributed: {reason}.")

def _fail(reason: str) -> None:
    raise DistributedError(reason)

def _json(v: Any) -> None:
    try: json.dumps(v, allow_nan=False)
    except (TypeError, ValueError): raise ValueError

def _contains_bad(v: Any) -> bool:
    if isinstance(v, dict): return any(k.lower() in _BAD or _contains_bad(x) for k,x in v.items())
    if isinstance(v, list): return any(_contains_bad(x) for x in v)
    return False

def _atomic(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".state-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, sort_keys=True, separators=(",", ":"), allow_nan=False); f.flush(); os.fsync(f.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name): os.unlink(name)

def _read(path: Path, default: dict[str, Any]) -> dict[str, Any]:
    if not path.exists(): return copy.deepcopy(default)
    try:
        obj=json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique, parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
        if not isinstance(obj,dict): raise ValueError
        return obj
    except Exception: _fail("state_invalid")

def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    d={}
    for k,v in pairs:
        if k in d: raise ValueError
        d[k]=v
    return d

def _valid_req(r: Any) -> bool:
    keys={"data_policy","capabilities","platforms","min_ram_mb","min_cpu_cores","gpu","min_storage_mb","max_latency_ms","max_cost","workload"}
    if not isinstance(r,dict) or set(r)-keys or r.get("data_policy") not in DATA_POLICIES:return False
    for k in ("capabilities","platforms"):
        if k in r and (not isinstance(r[k],list) or any(not isinstance(x,str) for x in r[k])): return False
    for k in ("min_ram_mb","min_cpu_cores","min_storage_mb","max_latency_ms","max_cost"):
        if k in r and (type(r[k]) not in (int,float) or r[k]<0):return False
    if "gpu" in r and type(r["gpu"]) is not bool:return False
    if "workload" in r and r["workload"] not in WORKLOAD_PREFERENCE:return False
    return True

def select_executor(requirements: dict[str, Any], nodes: list[dict[str, Any]], origin_id: str) -> dict[str, Any]:
    if not _valid_req(requirements): _fail("invalid_requirements")
    if not isinstance(nodes,list): _fail("invalid_node")
    seen=set(); rejected={}; ranked=[]; pref=WORKLOAD_PREFERENCE.get(requirements.get("workload","generic"))
    for n in nodes:
        if not isinstance(n,dict) or set(n)!=set(NODE_FIELDS) or n.get("kind") not in NODE_KINDS or n.get("node_id") in seen: _fail("invalid_node")
        seen.add(n["node_id"])
        if type(n["online"]) is not bool or type(n["load"]) not in (float,int) or not 0<=n["load"]<=1 or type(n["charging"]) is not bool or type(n["gpu"]) is not bool: _fail("invalid_node")
        if n["battery"] is not None and (type(n["battery"]) is not int or not 0<=n["battery"]<=100):_fail("invalid_node")
        reasons=[]; k=n["kind"]
        if not n["online"]: reasons.append("offline")
        if requirements["data_policy"]=="origin_only" and n["node_id"]!=origin_id or requirements["data_policy"]=="private" and k=="cloud": reasons.append("data_policy")
        if not set(requirements.get("capabilities",[]))<=set(n["capabilities"]):reasons.append("capabilities")
        if requirements.get("platforms") and n["platform"] not in requirements["platforms"]:reasons.append("platform")
        if n["ram_mb"]<requirements.get("min_ram_mb",0):reasons.append("ram")
        if n["cpu_cores"]<requirements.get("min_cpu_cores",0):reasons.append("cpu")
        if requirements.get("gpu") and not n["gpu"]:reasons.append("gpu")
        if n["storage_mb"]<requirements.get("min_storage_mb",0):reasons.append("storage")
        if n["latency_ms"]>requirements.get("max_latency_ms",float("inf")):reasons.append("latency")
        if n["cost"]>requirements.get("max_cost",float("inf")):reasons.append("cost")
        if n["load"]>MAX_LOAD:reasons.append("load")
        if k=="mobile" and not n["charging"] and (n["battery"] is None or n["battery"]<MIN_BATTERY):reasons.append("battery")
        if k in MAX_TEMPERATURE_C and n["temperature_c"] is not None and n["temperature_c"]>MAX_TEMPERATURE_C[k]:reasons.append("temperature")
        if reasons:rejected[n["node_id"]]=[x for x in NODE_REJECTIONS if x in reasons]
        else: ranked.append(n)
    ranked.sort(key=lambda n:(n["kind"]!=pref,n["load"],n["latency_ms"],n["cost"],n["node_id"]))
    ids=[n["node_id"] for n in ranked]
    return {"node_id":ids[0] if ids else None,"ranking":ids,"rejected":rejected}

class ProjectLocks:
    def __init__(self,directory: str|Path,clock: Callable[[],float]=time.time): self.path=Path(directory)/"locks.json"; self.clock=clock
    def _data(self):return _read(self.path,{"locks":{},"next":0})
    def acquire(self,project: str,holder_id: str,job_id: str)->dict[str,Any]:
        with _lock:
            d=self._data(); cur=d["locks"].get(project)
            if cur:
                if cur["holder_id"]==holder_id and cur["job_id"]==job_id:return cur
                _fail("project_locked")
            d["next"]+=1; cur={"project":project,"holder_id":holder_id,"job_id":job_id,"token":d["next"]}; d["locks"][project]=cur; _atomic(self.path,d); return cur
    def release(self,project: str,job_id: str,token: int)->None:
        with _lock:
            d=self._data(); c=d["locks"].get(project)
            if not c or c["job_id"]!=job_id or c["token"]!=token:_fail("stale_fencing")
            del d["locks"][project]; _atomic(self.path,d)
    def holder(self,project: str)->dict[str,Any]|None:
        with _lock:return self._data()["locks"].get(project)

class Coordinator:
    def __init__(self,directory: str|Path,node_id: str,clock: Callable[[],float]=time.time,locks: Any=None):
        self.directory=Path(directory); self.path=self.directory/"state.json"; self.node_id=node_id; self.clock=clock; self.locks=locks or ProjectLocks(self.directory/"locks",clock)
    def _d(self):return _read(self.path,{"jobs":{},"next_fencing":0,"transfers":{}})
    def _save(self,d):_atomic(self.path,d)
    def submit(self,spec):
        if not isinstance(spec,dict) or set(spec)!=set(JOB_FIELDS) or not all(isinstance(spec.get(k),str) and connect.IDENT_RE.fullmatch(spec[k]) for k in ("project","tool","idempotency_key")) or type(spec.get("idempotent")) is not bool or type(spec.get("writes")) is not bool or not isinstance(spec.get("inputs"),dict) or _contains_bad(spec.get("inputs")):
            _fail("invalid_job")
        if not _valid_req(spec.get("requirements")):_fail("invalid_requirements")
        with _lock:
            d=self._d()
            for j in d["jobs"].values():
                if j["owner_id"]==self.node_id and j["project"]==spec["project"] and j["idempotency_key"]==spec["idempotency_key"]:
                    if {k:j[k] for k in JOB_FIELDS}!=spec:_fail("idempotency_conflict")
                    return copy.deepcopy(j)
            jid=str(uuid.uuid4()); rec={**copy.deepcopy(spec),"job_id":jid,"origin_id":self.node_id,"owner_id":self.node_id,"state":"queued","attempts":0,"fencing_token":0,"lease":None,"checkpoint":None,"output":None,"reason":None}; d["jobs"][jid]=rec; self._save(d); return copy.deepcopy(rec)
    def job(self,job_id):
        j=self._d()["jobs"].get(job_id)
        if not j:_fail("unknown_job")
        return copy.deepcopy(j)
    def jobs(self):return copy.deepcopy(list(self._d()["jobs"].values()))
    def _owned(self,d,jid):
        j=d["jobs"].get(jid)
        if not j:_fail("unknown_job")
        if j["owner_id"]!=self.node_id:_fail("not_owner")
        return j
    def assign(self,job_id,nodes,ttl=LEASE_TTL):
        with _lock:
            d=self._d(); j=self._owned(d,job_id)
            if j["state"]=="needs_reconciliation":_fail("needs_reconciliation")
            if j["state"]!="queued":_fail("job_not_assignable")
            choice=select_executor(j["requirements"],nodes,j["origin_id"])
            if not choice["node_id"]:_fail("no_eligible_executor")
            if type(ttl) not in (int,float) or ttl<=0:_fail("invalid_lease")
            if j["writes"]: self.locks.acquire(j["project"],self.node_id,job_id)
            d["next_fencing"]+=1; j["attempts"]+=1; lease={"job_id":job_id,"lease_id":uuid.uuid4().hex,"origin_id":j["origin_id"],"owner_id":j["owner_id"],"executor_id":choice["node_id"],"fencing_token":d["next_fencing"],"issued_at":self.clock(),"expires_at":self.clock()+ttl,"attempt":j["attempts"],"project":j["project"],"tool":j["tool"],"idempotency_key":j["idempotency_key"],"idempotent":j["idempotent"],"writes":j["writes"],"inputs":copy.deepcopy(j["inputs"]),"checkpoint":copy.deepcopy(j["checkpoint"]),"approval":j.get("approval")}; j.update(state="running",fencing_token=lease["fencing_token"],lease=lease,reason=None); self._save(d);return copy.deepcopy(lease)
    def _lease(self,d,lease):
        if not isinstance(lease,dict) or set(lease)!=set(LEASE_FIELDS):_fail("lease_mismatch")
        if lease.get("owner_id")!=self.node_id:_fail("not_owner")
        j=self._owned(d,lease.get("job_id"))
        if lease["fencing_token"]<j["fencing_token"]:_fail("stale_fencing")
        if self.clock()>lease["expires_at"]:_fail("lease_expired")
        if not j["lease"]:_fail("stale_fencing")
        if lease!=j["lease"]:_fail("lease_mismatch")
        return j
    def heartbeat(self,lease):
        with _lock:
            d=self._d();j=self._lease(d,lease); j["lease"]["expires_at"]=self.clock()+LEASE_TTL;self._save(d);return copy.deepcopy(j["lease"])
    def checkpoint(self,lease,data):
        if not isinstance(data,dict) or _contains_bad(data):_fail("invalid_checkpoint")
        try:_json(data)
        except ValueError:_fail("invalid_checkpoint")
        with _lock:
            d=self._d();j=self._lease(d,lease);j["checkpoint"]=copy.deepcopy(data);j["lease"]["checkpoint"]=copy.deepcopy(data);self._save(d);return copy.deepcopy(j)
    def _release(self,j):
        if j["writes"] and j["lease"]:
            try:self.locks.release(j["project"],j["job_id"],self.locks.holder(j["project"])["token"])
            except (DistributedError,TypeError):pass
    def report(self,result):
        if not isinstance(result,dict) or set(result)!=set(RESULT_FIELDS) or result.get("status") not in ("succeeded","failed","ambiguous") or type(result.get("deduplicated")) is not bool:_fail("invalid_result")
        try:_json(result)
        except ValueError:_fail("invalid_result")
        with _lock:
            d=self._d()
            if result.get("owner_id")!=self.node_id:_fail("not_owner")
            j=d["jobs"].get(result.get("job_id"))
            if not j:_fail("unknown_job")
            if result["owner_id"]!=j["owner_id"]:_fail("not_owner")
            if j["owner_id"]!=self.node_id:_fail("not_owner")
            if j["state"]=="cancelled":_fail("stale_fencing")
            if result["fencing_token"]<j["fencing_token"]:_fail("stale_fencing")
            if not j["lease"] and result["fencing_token"]<=j["fencing_token"]:_fail("stale_fencing")
            if j["state"]=="succeeded":
                if j["output"]==result["output"]:return copy.deepcopy(j)
                _fail("result_conflict")
            l=j["lease"]
            if not l or any(result[k]!=l[r] for k,r in (("lease_id","lease_id"),("executor_id","executor_id"),("project","project"),("idempotency_key","idempotency_key"),("fencing_token","fencing_token"))):_fail("lease_mismatch")
            if self.clock()>l["expires_at"]:
                self._expire_one(d,j);self._save(d);_fail("lease_expired")
            j["output"]=copy.deepcopy(result["output"])
            if result["status"]=="succeeded":j["state"]="succeeded";self._release(j)
            elif result["status"]=="ambiguous":j["state"]="needs_reconciliation";j["reason"]="ambiguous_result"
            elif j["idempotent"] and not j["writes"] and j["attempts"]<MAX_AUTO_ATTEMPTS:j["state"]="queued";j["lease"]=None
            else:j["state"]="failed";self._release(j)
            self._save(d);return copy.deepcopy(j)
    def _expire_one(self,d,j):
        if j["idempotent"] and not j["writes"]:
            j["state"]="queued" if j["attempts"]<MAX_AUTO_ATTEMPTS else "failed"
            if j["state"]=="failed":self._release(j)
            else:j["lease"]=None
        else:j["state"]="needs_reconciliation";j["reason"]="lease_expired"
    def expire(self):
        with _lock:
            d=self._d();out=[]
            for j in d["jobs"].values():
                if j["state"]=="running" and self.clock()>j["lease"]["expires_at"]:self._expire_one(d,j);out.append(copy.deepcopy(j))
            self._save(d);return out
    def cancel(self,job_id):
        with _lock:
            d=self._d();j=self._owned(d,job_id)
            if j["state"] in ("succeeded","failed","cancelled"):return copy.deepcopy(j)
            if j["state"]=="running" and not (j["idempotent"] and not j["writes"]):j.update(state="needs_reconciliation",reason="cancel_requested")
            else:j.update(state="cancelled");self._release(j)
            self._save(d);return copy.deepcopy(j)
    def reconcile(self,job_id,observation):
        if not isinstance(observation,dict) or set(observation)!=set(OBSERVATION_FIELDS):_fail("observation_mismatch")
        with _lock:
            d=self._d();j=self._owned(d,job_id)
            if j["state"]!="needs_reconciliation":_fail("job_not_reconcilable")
            l=j["lease"]
            if any(observation[k]!=v for k,v in (("executor_id",l["executor_id"]),("owner_id",j["owner_id"]),("project",j["project"]),("idempotency_key",j["idempotency_key"]))):_fail("observation_mismatch")
            state=observation["state"]
            if state=="started":_fail("ambiguous_result")
            if state=="not_started" and self.clock()<=l["expires_at"]:_fail("lease_active")
            if state=="succeeded":j.update(state="succeeded",output=copy.deepcopy(observation["output"]),reason=None)
            elif state=="failed":j.update(state="queued" if j["idempotent"] and not j["writes"] and j["attempts"]<MAX_AUTO_ATTEMPTS else "failed",reason=None)
            elif state=="not_started":j.update(state="cancelled" if j["reason"]=="cancel_requested" else "queued",reason=None)
            else:_fail("observation_mismatch")
            self._release(j);self._save(d);return copy.deepcopy(j)
    def resolve(self,job_id,decision,approved_by):
        if decision not in DECISIONS:_fail("invalid_decision")
        if not isinstance(approved_by,str) or not approved_by.strip():_fail("approval_required")
        with _lock:
            d=self._d()
            prior=d["transfers"].get(job_id)
            if prior and prior["new_owner_id"]==new_owner_id:return copy.deepcopy(prior)
            j=self._owned(d,job_id)
            if j["state"]!="needs_reconciliation":_fail("job_not_reconcilable")
            if decision=="applied":j["state"]="succeeded"
            elif decision=="retry":j.update(state="queued",approval=approved_by)
            else:j["state"]="failed"
            j["reason"]=None;self._release(j);self._save(d);return copy.deepcopy(j)
    def transfer(self,job_id,new_owner_id,approved_by):
        if not isinstance(approved_by,str) or not approved_by.strip():_fail("approval_required")
        with _lock:
            d=self._d()
            prior=d["transfers"].get(job_id)
            if prior and prior["new_owner_id"]==new_owner_id:return copy.deepcopy(prior)
            j=self._owned(d,job_id)
            if j["state"]!="queued":_fail("job_not_transferable")
            bundle={"job_id":job_id,"origin_id":j["origin_id"],"previous_owner_id":self.node_id,"new_owner_id":new_owner_id,"approved_by":approved_by,"fencing_token":d["next_fencing"],"attempts":j["attempts"],"checkpoint":copy.deepcopy(j["checkpoint"]),"approval":approved_by,"spec":{k:copy.deepcopy(j[k]) for k in JOB_FIELDS}}
            d["transfers"][job_id]=bundle;j["owner_id"]=new_owner_id;self._save(d);return bundle
    def accept_transfer(self,bundle):
        if not isinstance(bundle,dict) or set(bundle)!=set(TRANSFER_FIELDS) or not isinstance(bundle.get("spec"),dict) or set(bundle["spec"])!=set(JOB_FIELDS):_fail("invalid_transfer")
        if bundle["new_owner_id"]!=self.node_id:_fail("not_owner")
        with _lock:
            d=self._d();j=d["jobs"].get(bundle["job_id"])
            if j:return copy.deepcopy(j)
            j={**copy.deepcopy(bundle["spec"]),"job_id":bundle["job_id"],"origin_id":bundle["origin_id"],"owner_id":self.node_id,"state":"queued","attempts":bundle["attempts"],"fencing_token":bundle["fencing_token"],"lease":None,"checkpoint":copy.deepcopy(bundle["checkpoint"]),"output":None,"reason":None,"approval":bundle["approval"]};d["jobs"][j["job_id"]]=j;d["next_fencing"]=max(d["next_fencing"],bundle["fencing_token"]);self._save(d);return copy.deepcopy(j)

class Executor:
    def __init__(self,directory: str|Path,node_id: str,clock: Callable[[],float]=time.time):self.directory=Path(directory);self.path=self.directory/"state.json";self.node_id=node_id;self.clock=clock
    def _d(self):return _read(self.path,{"effects":{},"fences":{}})
    def execute(self,lease,handler):
        if not isinstance(lease,dict) or set(lease)!=set(LEASE_FIELDS):_fail("invalid_lease")
        if lease["executor_id"]!=self.node_id:_fail("lease_mismatch")
        if self.clock()>lease["expires_at"]:_fail("lease_expired")
        key="|".join((lease["owner_id"],lease["project"],lease["idempotency_key"]))
        with _lock:
            d=self._d();prev=d["effects"].get(key);f=d["fences"].get(key,0)
            if lease["fencing_token"]<f:_fail("stale_fencing")
            content={k:lease[k] for k in ("tool","idempotent","writes","inputs")}
            if prev and prev.get("content")!=content:_fail("idempotency_conflict")
            if prev and prev["state"]=="succeeded":return self._result(lease,"succeeded",prev["result"]["output"],True)
            if prev and prev["state"]=="ambiguous":return self._result(lease,"ambiguous",None,True)
            if prev and prev["state"]=="failed" and not lease["idempotent"]:return self._result(lease,"ambiguous",None,True)
            if prev and prev["state"]=="started" and not lease["idempotent"] and not (lease["approval"] and lease["fencing_token"]>f):return self._result(lease,"ambiguous",None,True)
            if prev and prev["state"]=="failed" and not lease["idempotent"]:return self._result(lease,"ambiguous",None,True)
            d["fences"][key]=max(f,lease["fencing_token"]);d["effects"][key]={"state":"started","lease_id":lease["lease_id"],"lease":copy.deepcopy(lease),"content":content,"result":None};_atomic(self.path,d)
        try:
            output=handler(copy.deepcopy(lease));_json(output)
            status="succeeded"
        except Exception:
            output=None;status="failed" if lease["idempotent"] else "ambiguous"
        result=self._result(lease,status,output,False)
        with _lock:
            d=self._d();d["effects"][key].update(state=status,result=result);_atomic(self.path,d)
        return result
    def _result(self,l,status,output,dedup):return {"job_id":l["job_id"],"lease_id":l["lease_id"],"owner_id":l["owner_id"],"executor_id":l["executor_id"],"project":l["project"],"idempotency_key":l["idempotency_key"],"fencing_token":l["fencing_token"],"status":status,"output":output,"deduplicated":dedup}
    def inspect(self,owner_id,project,idempotency_key):
        d=self._d();key="|".join((owner_id,project,idempotency_key));e=d["effects"].get(key)
        state=e["state"] if e else "not_started";out=e["result"]["output"] if e and state in ("succeeded","failed") else None
        return {"executor_id":self.node_id,"owner_id":owner_id,"project":project,"idempotency_key":idempotency_key,"state":state,"output":out}
