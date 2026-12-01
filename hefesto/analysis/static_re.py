"""Bounded offline APK, ZIP, ELF and firmware inspection plus read-only radio diagnostics.

Public functions: prepare_workcopy, verify_integrity, analyze, inspect_archive, inspect_elf,
inspect_firmware, shannon_entropy, adapter_status, adapter_command, run_adapter, adb_command,
diagnose_radio, compatibility_matrix, recommend, evaluate_request, tool_manifest, register_tool.
Samples are never executed or extracted. All conclusions remain uncertain and are evidence only.
"""
from __future__ import annotations
import hashlib, io, math, os, re, shutil, stat, struct, subprocess, time, zipfile
from pathlib import Path, PurePosixPath
from typing import Protocol, runtime_checkable
from hefesto.util import HefestoError
SCHEMA_VERSION="0.1.0"; TOOL_ID="analysis.static"; KINDS=("apk","zip","elf","firmware"); CERTAINTY_POSSIBLE=False
DEFAULT_LIMITS={"max_file_bytes":268435456,"max_entries":4096,"max_entry_bytes":67108864,"max_total_bytes":536870912,"max_ratio":100}; RATIO_MIN_BYTES=65536
REASONS=("invalid_limits","invalid_source","source_symlink","file_too_large","invalid_workspace","source_changed","integrity_mismatch","invalid_archive","unsafe_path","symlink_entry","duplicate_entry","encrypted_entry","too_many_entries","entry_too_large","archive_too_large","compression_bomb","invalid_elf","unknown_adapter","unsupported_input","execution_forbidden","invalid_output_dir","invalid_serial","forbidden_command","invalid_authorization","approval_required","device_not_authorized","authorization_expired","transport_failed","invalid_diagnostic","invalid_candidate")
UNCERTAINTY_CODES=("origin_unverified","signature_not_verified","dex_not_decompiled","dex_magic_mismatch","binary_manifest_not_decoded","manifest_unrecognized","unknown_machine","empty_input","no_known_signature","signature_match_not_proof","high_entropy","adapter_unavailable","probe_unavailable","self_reported_properties","compatibility_unknown")
WORKCOPY_FIELDS=("sha256","size","path","workspace"); REPORT_FIELDS=("schema_version","kind","sha256","size","analyzed_at","workcopy","details","uncertainty","certain","executed")
ARCHIVE_FIELDS=("entries","entry_count","total_bytes","is_apk","has_manifest","manifest_format","dex_files","native_libs","uncertainty"); ENTRY_FIELDS=("name","size","compressed_size")
ELF_FIELDS=("elf_class","endianness","machine","machine_code","elf_type","uncertainty"); ELF_MACHINES={3:"x86",8:"mips",40:"arm",62:"x86_64",183:"aarch64",243:"riscv"}
FIRMWARE_FIELDS=("size","entropy","entropy_class","signatures","signatures_truncated","uncertainty"); SIGNATURE_HIT_FIELDS=("name","offset")
FIRMWARE_SIGNATURES={"android_boot":b"ANDROID!","android_sparse":b"\x3a\xff\x26\xed","dex":b"dex\n","elf":b"\x7fELF","gzip":b"\x1f\x8b\x08","squashfs_le":b"hsqs","uboot_uimage":b"\x27\x05\x19\x56","xz":b"\xfd7zXZ\x00","zip_local":b"PK\x03\x04"}
MAX_SIGNATURE_HITS=64; LOW_ENTROPY=1.0; HIGH_ENTROPY=7.5
ADAPTERS=("jadx","apktool","binwalk"); ADAPTER_ARGUMENTS={"jadx":("--output-dir","{output}","{input}"),"apktool":("d","--output","{output}","{input}"),"binwalk":("{input}",)}; ADAPTER_KINDS={"jadx":("apk",),"apktool":("apk",),"binwalk":KINDS}; ADAPTER_STATUS=("completed","failed","timeout","unavailable"); ADAPTER_RESULT_FIELDS=("adapter","status","available","exit_code","output_dir","output_excerpt","sha256","uncertainty"); ADAPTER_TIMEOUT=600; MAX_ADAPTER_OUTPUT=65536
OWNERSHIP=("owned","authorized"); ADB_PROBES={n:("shell","getprop",p) for n,p in (("model","ro.product.model"),("manufacturer","ro.product.manufacturer"),("device","ro.product.device"),("android_version","ro.build.version.release"),("sdk","ro.build.version.sdk"),("build_fingerprint","ro.build.fingerprint"),("abi","ro.product.cpu.abi"),("flash_locked","ro.boot.flash.locked"))}
AUTHORIZATION_FIELDS=("serial","ownership","approved_by","adb_authorized","expires_at"); DIAGNOSTIC_FIELDS=("serial","read_only","observed_at","properties","missing","uncertainty","certain"); MAX_PROPERTY_LENGTH=128
CANDIDATE_FIELDS=("source","evidence_reference","published_sha256","image_sha256","models","devices","abis","base_fingerprints"); CANDIDATE_SOURCES=("official_vendor","community","unknown")
MATRIX_FIELDS=("rows","compatible","uncertainty"); ROW_FIELDS=("requirement","status"); MATRIX_REQUIREMENTS=("model","device","abi","build_fingerprint","source","integrity"); MATRIX_STATUS=("match","mismatch","unknown")
ALTERNATIVES=("verified_official_update","launcher","own_app"); ALTERNATIVE_FIELDS=("alternative","modifies_system","requires_confirmation","preconditions"); OFFICIAL_PRECONDITIONS=("vendor_instructions","backup","stable_power","owner_confirmation")
ACTION_TARGETS={"official_update":("system_image",),"flash_image":("system_image",),"install_launcher":("launcher",),"install_own_app":("user_app",)}; ACTIONS=tuple(ACTION_TARGETS); FORBIDDEN_ACTIONS=("unlock_bootloader","bypass_drm","write_can_bus","flash_mcu","root_device"); FORBIDDEN_TARGETS=("can_bus","driving_system","safety_system","power_system","bootloader","drm","critical_mcu")
REQUEST_FIELDS=("action","targets"); RECOVERY_FIELDS=("backup_sha256","restore_image_sha256","restore_steps","tested"); APPROVAL_FIELDS=("serial","image_sha256","approved_by","confirmed","expires_at"); DECISIONS=("rejected","blocked","eligible_manual","allowed_noninvasive"); DECISION_REASONS=("invalid_request","unsafe_modification","unknown_action","unknown_target","target_mismatch","missing_diagnostic","incompatible_firmware","missing_recovery_plan","missing_authorization"); DECISION_FIELDS=("decision","action","reasons","executes","requires_confirmation","alternatives")
class StaticAnalysisError(HefestoError):
    def __init__(self, reason): self.reason=reason; super().__init__(reason)
def _fail(reason): raise StaticAnalysisError(reason)
def _limits(limits):
    if limits is None:return dict(DEFAULT_LIMITS)
    if not isinstance(limits,dict) or set(limits)-set(DEFAULT_LIMITS):_fail("invalid_limits")
    out=dict(DEFAULT_LIMITS)
    for k,v in limits.items():
        if type(v)is not int or not 1<=v<=DEFAULT_LIMITS[k]:_fail("invalid_limits")
        out[k]=v
    return out
def _read(path,limits=None):
    lim=_limits(limits); p=Path(path)
    try:
        if p.is_symlink():_fail("source_symlink")
        st=p.stat()
        if not stat.S_ISREG(st.st_mode):_fail("invalid_source")
        if st.st_size>lim["max_file_bytes"]:_fail("file_too_large")
        data=p.read_bytes()
    except StaticAnalysisError:raise
    except (OSError,TypeError,ValueError):_fail("invalid_source")
    if len(data)>lim["max_file_bytes"]:_fail("file_too_large")
    return data
def _hash(path):
    try:return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except (OSError,TypeError):return None
def prepare_workcopy(source,workspace,limits=None):
    lim=_limits(limits); p=Path(source)
    if p.is_symlink():_fail("source_symlink")
    try:
        if not p.is_file():_fail("invalid_source")
        if p.stat().st_size>lim["max_file_bytes"]:_fail("file_too_large")
        data=_read(p,lim); w=Path(workspace)
        if w.exists() and not w.is_dir():_fail("invalid_workspace")
        w.mkdir(parents=True,exist_ok=True); w=w.resolve(); digest=hashlib.sha256(data).hexdigest(); target=w/(digest+".bin")
        if target.exists() and target.read_bytes()!=data:_fail("integrity_mismatch")
        if not target.exists():target.write_bytes(data)
        target.chmod(stat.S_IRUSR|stat.S_IRGRP|stat.S_IROTH)
        return {"sha256":digest,"size":len(data),"path":str(target),"workspace":str(w)}
    except StaticAnalysisError:raise
    except (OSError,TypeError,ValueError):_fail("invalid_workspace")
def verify_integrity(source,workcopy):
    s=_hash(source)
    if s is None:_fail("source_changed")
    if not isinstance(workcopy,dict) or set(workcopy)!=set(WORKCOPY_FIELDS):_fail("integrity_mismatch")
    if _hash(workcopy.get("path"))!=workcopy.get("sha256"):_fail("integrity_mismatch")
    if s!=workcopy["sha256"]:_fail("source_changed")
    return s
def _archive_data(data,limits=None):
    lim=_limits(limits); entries=[]; names=set(); total=0; unc={"origin_unverified"}
    try:z=zipfile.ZipFile(io.BytesIO(data))
    except Exception:_fail("invalid_archive")
    infos=z.infolist()
    if len(infos)>lim["max_entries"]:_fail("too_many_entries")
    for i in infos:
        n=i.filename; pp=PurePosixPath(n.replace("\\","/")); mode=(i.external_attr>>16)&0xffff
        if n.startswith(("/","\\")) or "\\\\" in n or ":" in n or any(ord(c)<32 for c in n) or ".." in pp.parts:_fail("unsafe_path")
        if stat.S_ISLNK(mode):_fail("symlink_entry")
        if n.casefold() in names:_fail("duplicate_entry")
        names.add(n.casefold())
        if i.flag_bits&1:_fail("encrypted_entry")
        if i.file_size>lim["max_entry_bytes"]:_fail("entry_too_large")
        total+=i.file_size
        if total>lim["max_total_bytes"]:_fail("archive_too_large")
        if i.file_size>RATIO_MIN_BYTES and i.file_size>max(1,i.compress_size)*lim["max_ratio"]:_fail("compression_bomb")
        entries.append({"name":n,"size":i.file_size,"compressed_size":i.compress_size})
    root={i.filename:i for i in infos}; has="AndroidManifest.xml" in root; fmt=None; dex=[]; libs=[]
    if has:
        try:b=z.read(root["AndroidManifest.xml"])
        except Exception:_fail("invalid_archive")
        fmt="binary_xml" if b.startswith(b"\x03\x00\x08\x00") else "text_xml" if b.lstrip().startswith(b"<") else "unknown"
        if fmt=="binary_xml":unc.add("binary_manifest_not_decoded")
        elif fmt=="unknown":unc.add("manifest_unrecognized")
    for i in infos:
        if "/" not in i.filename and re.fullmatch(r"classes(?:\d+)?\.dex",i.filename):
            try:good=z.read(i).startswith(b"dex\n")
            except Exception:_fail("invalid_archive")
            if good:dex.append(i.filename); unc.add("dex_not_decompiled")
            else:unc.add("dex_magic_mismatch")
        if i.filename.startswith("lib/") and i.filename.endswith(".so"):libs.append(i.filename)
    if has:unc.add("signature_not_verified")
    return {"entries":sorted(entries,key=lambda x:x["name"]),"entry_count":len(entries),"total_bytes":total,"is_apk":has,"has_manifest":has,"manifest_format":fmt,"dex_files":sorted(dex),"native_libs":sorted(libs),"uncertainty":sorted(unc)}
def inspect_archive(path,limits=None):return _archive_data(_read(path,limits),limits)
def inspect_elf(path,limits=None):
    b=_read(path,limits)
    if len(b)<16 or b[:4]!=b"\x7fELF" or b[4] not in (1,2) or b[5] not in (1,2):_fail("invalid_elf")
    cl=32 if b[4]==1 else 64; size=52 if cl==32 else 64
    if len(b)<size:_fail("invalid_elf")
    order="<" if b[5]==1 else ">"; typ,mach=struct.unpack_from(order+"HH",b,16); name=ELF_MACHINES.get(mach,"unknown")
    return {"elf_class":cl,"endianness":"little" if b[5]==1 else "big","machine":name,"machine_code":mach,"elf_type":{1:"relocatable",2:"executable",3:"shared",4:"core"}.get(typ,"unknown"),"uncertainty":sorted(["origin_unverified"]+( ["unknown_machine"] if name=="unknown" else []))}
def shannon_entropy(data):
    if not data:return 0.0
    counts=[0]*256
    for b in data:counts[b]+=1
    n=len(data); return -sum((c/n)*math.log2(c/n) for c in counts if c)
def _firmware(data):
    ent=shannon_entropy(data); cls="high" if ent>=HIGH_ENTROPY else "low" if ent<LOW_ENTROPY else "medium"; hits=[]
    for name,magic in FIRMWARE_SIGNATURES.items():
        pos=0
        while True:
            ix=data.find(magic,pos)
            if ix<0:break
            hits.append({"name":name,"offset":ix});pos=ix+1
    hits.sort(key=lambda x:(x["offset"],x["name"])); truncated=len(hits)>MAX_SIGNATURE_HITS; hits=hits[:MAX_SIGNATURE_HITS]; u={"origin_unverified"}
    if not data:u.add("empty_input")
    if not hits:u.add("no_known_signature")
    else:u.add("signature_match_not_proof")
    if ent>=HIGH_ENTROPY:u.add("high_entropy")
    return {"size":len(data),"entropy":ent,"entropy_class":cls,"signatures":hits,"signatures_truncated":truncated,"uncertainty":sorted(u)}
def inspect_firmware(path,limits=None):return _firmware(_read(path,limits))
def analyze(source,workspace,limits=None,clock=time.time):
    wc=prepare_workcopy(source,workspace,limits); data=_read(wc["path"],limits)
    if hashlib.sha256(data).hexdigest()!=wc["sha256"]:_fail("integrity_mismatch")
    if data.startswith(b"\x7fELF"):kind="elf"; details=inspect_elf(wc["path"],limits)
    elif data.startswith(b"PK\x03\x04"):details=inspect_archive(wc["path"],limits); kind="apk" if details["is_apk"] else "zip"
    else:kind="firmware"; details=_firmware(data)
    return {"schema_version":SCHEMA_VERSION,"kind":kind,"sha256":wc["sha256"],"size":wc["size"],"analyzed_at":clock(),"workcopy":wc,"details":details,"uncertainty":details["uncertainty"],"certain":False,"executed":False}
def adapter_status(which=shutil.which):
    result={}
    for a in ADAPTERS:
        try:p=which(a)
        except OSError:p=None
        result[a]={"available":bool(p),"path":p}
    return result
def _validate_wc(wc):
    if not isinstance(wc,dict) or set(wc)!=set(WORKCOPY_FIELDS):_fail("invalid_workspace")
    try:p=Path(wc["path"]).resolve(); w=Path(wc["workspace"]).resolve(); p.relative_to(w)
    except Exception:_fail("invalid_workspace")
    if _hash(p)!=wc["sha256"]:_fail("integrity_mismatch")
    data=_read(p); kind="elf" if data.startswith(b"\x7fELF") else "zip" if data.startswith(b"PK\x03\x04") else "firmware"
    if kind=="zip":kind="apk" if _archive_data(data)["is_apk"] else "zip"
    return p,w,data,kind
def adapter_command(adapter,workcopy,which=shutil.which):
    if adapter not in ADAPTERS:_fail("unknown_adapter")
    p,w,data,kind=_validate_wc(workcopy)
    if kind not in ADAPTER_KINDS[adapter]:_fail("unsupported_input")
    try:exe=which(adapter)
    except OSError:exe=None
    if not exe:return None
    ep=Path(exe)
    if not ep.is_absolute() or ep.resolve()==p or w==ep.resolve() or w in ep.resolve().parents:_fail("execution_forbidden")
    out=w/(adapter+"-out"); argv=[str(ep)]+[str(out) if x=="{output}" else str(p) if x=="{input}" else x for x in ADAPTER_ARGUMENTS[adapter]]
    if ep.suffix.lower() in (".bat",".cmd") and any(any(c in x for c in '&|<>^%"!') for x in argv):_fail("execution_forbidden")
    if out.exists():_fail("invalid_output_dir")
    return argv
def run_adapter(adapter,workcopy,which=shutil.which,runner=subprocess.run,timeout=ADAPTER_TIMEOUT):
    if type(timeout)is not int or not 1<=timeout<=ADAPTER_TIMEOUT:_fail("invalid_limits")
    argv=adapter_command(adapter,workcopy,which); p=Path(workcopy["path"]); out=Path(workcopy["workspace"])/(adapter+"-out")
    if argv is None:return {"adapter":adapter,"status":"unavailable","available":False,"exit_code":None,"output_dir":None,"output_excerpt":"","sha256":workcopy["sha256"],"uncertainty":["adapter_unavailable"]}
    try:r=runner(argv,capture_output=True,text=True,errors="replace",timeout=timeout); code=r.returncode; status="completed" if code==0 else "failed"; excerpt=(str(r.stdout)+str(r.stderr))[:MAX_ADAPTER_OUTPUT]
    except subprocess.TimeoutExpired as e:code=None;status="timeout";excerpt=(str(e.stdout or "")+str(e.stderr or ""))[:MAX_ADAPTER_OUTPUT]
    except OSError:code=None;status="failed";excerpt=""
    if _hash(p)!=workcopy["sha256"]:_fail("integrity_mismatch")
    if out.exists() and (not out.is_dir() or not any(out.iterdir())):_fail("invalid_output_dir")
    return {"adapter":adapter,"status":status,"available":True,"exit_code":code,"output_dir":str(out) if adapter in ("jadx","apktool") else None,"output_excerpt":excerpt,"sha256":workcopy["sha256"],"uncertainty":[]}
def adb_command(serial,probe):
    if not isinstance(serial,str) or not re.fullmatch(r"[A-Za-z0-9._:-]{1,64}",serial) or serial.startswith("-"):_fail("invalid_serial")
    if probe not in ADB_PROBES:_fail("forbidden_command")
    return ["adb","-s",serial,*ADB_PROBES[probe]]
@runtime_checkable
class RadioTransport(Protocol):
    def query(self,serial:str,probe:str)->str: ...
def diagnose_radio(authorization,transport,clock=time.time):
    if not isinstance(authorization,dict) or set(authorization)!=set(AUTHORIZATION_FIELDS):_fail("invalid_authorization")
    serial=authorization["serial"]; adb_command(serial,"model")
    if not isinstance(authorization["expires_at"],(int,float)) or isinstance(authorization["expires_at"],bool):_fail("invalid_authorization")
    if not isinstance(authorization["approved_by"],str) or not authorization["approved_by"].strip():_fail("approval_required")
    if authorization["ownership"] not in OWNERSHIP or authorization["adb_authorized"] is not True:_fail("device_not_authorized")
    if clock()>authorization["expires_at"]:_fail("authorization_expired")
    props={}; missing=[]
    for probe in ADB_PROBES:
        try:v=transport.query(serial,probe)
        except Exception:v=None
        if not isinstance(v,str) or not v.strip():missing.append(probe);continue
        clean="".join(c for c in v if c.isprintable()).strip()[:MAX_PROPERTY_LENGTH]
        if clean:props[probe]=clean
        else:missing.append(probe)
    if len(missing)==len(ADB_PROBES):_fail("transport_failed")
    u={"self_reported_properties"}
    if missing:u.add("probe_unavailable")
    return {"serial":serial,"read_only":True,"observed_at":clock(),"properties":props,"missing":sorted(missing),"uncertainty":sorted(u),"certain":False}
def _candidate_ok(c):
    return isinstance(c,dict) and set(c)==set(CANDIDATE_FIELDS) and c["source"] in CANDIDATE_SOURCES and (c["evidence_reference"] is None or isinstance(c["evidence_reference"],str)) and all(c[k] is None or isinstance(c[k],str) for k in ("published_sha256","image_sha256")) and all(isinstance(c[k],list) and all(isinstance(x,str) for x in c[k]) for k in ("models","devices","abis","base_fingerprints"))
def _diag_ok(d):
    return isinstance(d,dict) and set(d)==set(DIAGNOSTIC_FIELDS) and d["read_only"] is True and isinstance(d["serial"],str) and isinstance(d["properties"],dict) and all(isinstance(k,str) and isinstance(v,str) for k,v in d["properties"].items()) and isinstance(d["missing"],list) and isinstance(d["uncertainty"],list) and d["certain"] is False
def compatibility_matrix(diagnostic,candidate):
    if not _diag_ok(diagnostic):_fail("invalid_diagnostic")
    if not _candidate_ok(candidate):_fail("invalid_candidate")
    props=diagnostic["properties"]; rows=[]
    for prop,cf,req in (("model","models","model"),("device","devices","device"),("abi","abis","abi"),("build_fingerprint","base_fingerprints","build_fingerprint")):
        val=props.get(prop); vals=candidate[cf]; status="unknown" if not val or not vals else "match" if val in vals else "mismatch"; rows.append({"requirement":req,"status":status})
    s=candidate["source"]; rows.append({"requirement":"source","status":"match" if s=="official_vendor" and candidate["evidence_reference"] else "mismatch" if s=="community" else "unknown"})
    a,b=candidate["published_sha256"],candidate["image_sha256"]; valid=lambda x:isinstance(x,str) and re.fullmatch(r"[0-9a-f]{64}",x)
    rows.append({"requirement":"integrity","status":"unknown" if not valid(a) or not valid(b) else "match" if a==b else "mismatch"})
    u=["compatibility_unknown"] if any(x["status"]=="unknown" for x in rows) else []
    return {"rows":rows,"compatible":all(x["status"]=="match" for x in rows),"uncertainty":u}
def recommend(diagnostic,candidate=None):
    result=[]
    if _diag_ok(diagnostic) and _candidate_ok(candidate):
        try:
            if compatibility_matrix(diagnostic,candidate)["compatible"]:result.append({"alternative":"verified_official_update","modifies_system":True,"requires_confirmation":True,"preconditions":list(OFFICIAL_PRECONDITIONS)})
        except StaticAnalysisError:pass
    return result+[{"alternative":a,"modifies_system":False,"requires_confirmation":True,"preconditions":[]} for a in ("launcher","own_app")]
def _sha(x):return isinstance(x,str) and re.fullmatch(r"[0-9a-f]{64}",x)is not None
def evaluate_request(request,diagnostic=None,candidate=None,recovery_plan=None,approval=None,clock=time.time):
    act=request.get("action") if isinstance(request,dict) else None; targets=request.get("targets") if isinstance(request,dict) else None; reason=None
    if not isinstance(request,dict) or set(request)!=set(REQUEST_FIELDS) or not isinstance(act,str) or not isinstance(targets,list) or not targets or any(not isinstance(x,str) for x in targets):reason="invalid_request"
    elif act in FORBIDDEN_ACTIONS or any(x in FORBIDDEN_TARGETS for x in targets):reason="unsafe_modification"
    elif act not in ACTION_TARGETS:reason="unknown_action"
    elif any(x not in {y for ys in ACTION_TARGETS.values() for y in ys} for x in targets):reason="unknown_target"
    elif tuple(targets)!=ACTION_TARGETS[act]:reason="target_mismatch"
    alternatives=[x["alternative"] for x in recommend(diagnostic,candidate)] if _diag_ok(diagnostic) else ["launcher","own_app"]
    if reason:return {"decision":"rejected","action":act if isinstance(act,str) else "","reasons":[reason],"executes":False,"requires_confirmation":True,"alternatives":alternatives}
    if not _diag_ok(diagnostic):return {"decision":"blocked","action":act,"reasons":["missing_diagnostic"],"executes":False,"requires_confirmation":True,"alternatives":alternatives}
    if act in ("install_launcher","install_own_app"):return {"decision":"allowed_noninvasive","action":act,"reasons":[],"executes":False,"requires_confirmation":True,"alternatives":alternatives}
    reasons=[]
    try:
        if not _candidate_ok(candidate) or not compatibility_matrix(diagnostic,candidate)["compatible"]:reasons.append("incompatible_firmware")
    except StaticAnalysisError:reasons.append("incompatible_firmware")
    rp=recovery_plan
    if not isinstance(rp,dict) or set(rp)!=set(RECOVERY_FIELDS) or not _sha(rp.get("backup_sha256")) or not _sha(rp.get("restore_image_sha256")) or not isinstance(rp.get("restore_steps"),list) or not rp["restore_steps"] or any(not isinstance(x,str) or not x.strip() for x in rp["restore_steps"]) or rp.get("tested") is not True:reasons.append("missing_recovery_plan")
    ap=approval
    if not isinstance(ap,dict) or set(ap)!=set(APPROVAL_FIELDS) or ap.get("serial")!=diagnostic["serial"] or not _candidate_ok(candidate) or ap.get("image_sha256")!=candidate.get("image_sha256") or not isinstance(ap.get("approved_by"),str) or not ap["approved_by"].strip() or ap.get("confirmed") is not True or not isinstance(ap.get("expires_at"),(int,float)) or isinstance(ap.get("expires_at"),bool) or clock()>ap["expires_at"]:reasons.append("missing_authorization")
    return {"decision":"blocked" if reasons else "eligible_manual","action":act,"reasons":reasons,"executes":False,"requires_confirmation":True,"alternatives":alternatives}
def tool_manifest():
    return {"schema_version":"0.1.0","id":"analysis.static","version":"1.0.0","description":"Inspección estática offline y diagnóstico Android de solo lectura.","spdx_license":"MIT","platforms":["windows","linux","android"],"dependencies":[],"inputs":[{"name":"artifact","type":"artifact","required":True,"description":"Artefacto para inspección estática limitada."}],"outputs":[{"name":"report","type":"object","required":True,"description":"Informe incierto con evidencias."}],"network_requirements":{"mode":"none","hosts":[]},"hardware_requirements":{"min_ram_mb":64,"min_disk_mb":1,"gpu":"none","devices":[]},"effects":["filesystem_write","process_spawn","device_access"],"permissions":[{"scope":"filesystem.read","target":"workspace"},{"scope":"filesystem.write","target":"workspace"},{"scope":"process.exec","target":"binary:jadx"},{"scope":"process.exec","target":"binary:apktool"},{"scope":"process.exec","target":"binary:binwalk"},{"scope":"device.use","target":"android"}],"resource_limits":{"timeout_seconds":600,"max_memory_mb":512,"max_output_bytes":65536,"max_processes":3},"risk_level":"high","cancellation":{"mode":"cooperative","grace_seconds":5},"verification":{"method":"contract_test","reference":"tests/test_static_analysis.py"},"allows_arbitrary_shell":False}
def register_tool(registry):return registry.register(tool_manifest())

