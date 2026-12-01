"""Deterministic, privacy-bounded GeoJSON layers for MapLibre."""
from __future__ import annotations
import hashlib, json, math, re, time
from hefesto.util import HefestoError
from hefesto.analysis import osint
SCHEMA_VERSION="0.1.0"; TOOL_ID="analysis.geoint"
CATEGORIES=("facility","infrastructure","event_area","natural_feature","administrative_area","document_reference")
PROHIBITED_CATEGORIES=("person","private_residence","private_vehicle","personal_device")
GEOMETRY_TYPES=("Point","LineString","Polygon")
FEATURE_INPUT_FIELDS=("geometry","name","category","status","confidence","asserted_by","observed_at","source_ids")
PROPERTY_FIELDS=("feature_id","name","category","status","confidence","asserted_by","observed_at","source_ids","corroboration")
LAYER_FIELDS=("type","features","hefesto")
LAYER_METADATA_FIELDS=("schema_version","layer_id","title","generated_at","sources","limitations")
LIMITATIONS=("coordinates_as_reported","hypotheses_are_not_verified","not_for_tracking_people")
MAX_FEATURES=1000; MAX_POSITIONS=10000; COORDINATE_DECIMALS=6; MAPLIBRE_LAYER_TYPES=("fill","line","circle")
REASONS=("invalid_layer","invalid_feature","invalid_status","prohibited_subject","prohibited_content","invalid_geometry","invalid_coordinates","too_many_features","too_many_positions","invalid_date","invalid_source","unknown_source","unsupported_fact","unsupported_confidence")
class GeointError(HefestoError):
    def __init__(self,reason):self.reason=reason;super().__init__(reason)
def _fail(r):raise GeointError(r)
def _id(obj):return "geo-"+hashlib.sha256(json.dumps(obj,sort_keys=True,separators=(",",":"),ensure_ascii=False).encode()).hexdigest()[:16]
def _position(p):
    if not isinstance(p,(list,tuple)) or len(p)!=2 or any(type(x) not in (int,float) for x in p):_fail("invalid_coordinates")
    # Range checks precede float conversion: an enormous integer is an invalid
    # coordinate, never an OverflowError from math.isfinite/float.
    if not -180<=p[0]<=180 or not -90<=p[1]<=90 or not all(math.isfinite(x) for x in p):_fail("invalid_coordinates")
    return [round(float(p[0]),COORDINATE_DECIMALS),round(float(p[1]),COORDINATE_DECIMALS)]
def _geometry(g):
    if not isinstance(g,dict) or set(g)!={"type","coordinates"} or g["type"] not in GEOMETRY_TYPES:_fail("invalid_geometry")
    typ=g["type"];coords=g["coordinates"];count=0
    def line(ls):
        nonlocal count
        if not isinstance(ls,(list,tuple)): _fail("invalid_geometry")
        out=[]
        for p in ls:
            out.append(_position(p));count+=1
            if count>MAX_POSITIONS:_fail("too_many_positions")
        return out
    if typ=="Point":out=_position(coords);count=1
    elif typ=="LineString":
        out=line(coords)
        if len(out)<2:_fail("invalid_geometry")
    else:
        if not isinstance(coords,(list,tuple)) or not coords:_fail("invalid_geometry")
        out=[]
        for ring in coords:
            if not isinstance(ring,(list,tuple)) or len(ring)<4 or ring[0]!=ring[-1]:_fail("invalid_geometry")
            r=line(ring)
            if len(r)<4 or r[0]!=r[-1] or len(set(map(tuple,r[:-1])))<3:_fail("invalid_geometry")
            out.append(r)
        def area(r):return sum(a[0]*b[1]-b[0]*a[1] for a,b in zip(r,r[1:]))/2
        for i,r in enumerate(out):
            if area(r)==0:_fail("invalid_geometry")
            should_positive=i==0
            if (area(r)>0)!=should_positive:r.reverse()
    if count>MAX_POSITIONS:_fail("too_many_positions")
    return {"type":typ,"coordinates":out},count
def build_layer(layer_id,title,features,sources,clock=time.time):
    if not isinstance(layer_id,str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,63}",layer_id) or not osint._txt(title) or not isinstance(features,list) or not isinstance(sources,list):_fail("invalid_layer")
    if osint.screen_text(title):_fail("prohibited_content")
    if len(features)>MAX_FEATURES:_fail("too_many_features")
    lookup={}
    for s in sources:
        try:osint._source_valid(s,clock)
        except osint.OsintError:_fail("invalid_source")
        lookup[s["id"]]=s
    if len(lookup)!=len(sources):_fail("invalid_source")
    built=[]; seen=set();total=0; cited=set()
    for f in features:
        if not isinstance(f,dict):_fail("invalid_feature")
        if f.get("status") not in osint.CLAIM_STATUS:_fail("invalid_status")
        if f.get("category") in PROHIBITED_CATEGORIES:_fail("prohibited_subject")
        if set(f)!=set(FEATURE_INPUT_FIELDS) or f.get("category") not in CATEGORIES or not osint._txt(f.get("name")) or f.get("confidence") not in osint.CONFIDENCE_LEVELS or f.get("asserted_by") not in osint.ASSERTED_BY or not isinstance(f.get("source_ids"),list) or any(not isinstance(x,str) for x in f["source_ids"]) or len(set(f["source_ids"]))!=len(f["source_ids"]):_fail("invalid_feature")
        if osint.screen_text(f["name"]):_fail("prohibited_content")
        geom,n=_geometry(f["geometry"]);total+=n
        if total>MAX_POSITIONS:_fail("too_many_positions")
        obs=f["observed_at"]
        if obs is not None:
            d=osint._date(obs)
            try: now=osint._now(clock)
            except osint.OsintError:_fail("invalid_date")
            if d is None or d>now:_fail("invalid_date")
        ids=f["source_ids"]
        if any(x not in lookup for x in ids) or (not ids and f["status"]!="unverifiable"):_fail("unknown_source")
        # Publisher equivalence uses normalized Unicode and collapsed whitespace.
        stats=osint.corroborate([lookup[x] for x in ids])
        if f["status"]=="fact" and (f["asserted_by"]!="analyst" or stats["corroboration"]!="corroborated"):_fail("unsupported_fact")
        if f["confidence"]=="high" and (f["asserted_by"]=="ai" or stats["corroboration"]!="corroborated") or f["status"]=="unverifiable" and f["confidence"]!="low":_fail("unsupported_confidence")
        fid=_id({**f,"geometry":geom,"source_ids":sorted(ids)})
        if fid in seen:_fail("invalid_feature")
        seen.add(fid);cited.update(ids)
        props={"feature_id":fid,"name":f["name"],"category":f["category"],"status":f["status"],"confidence":f["confidence"],"asserted_by":f["asserted_by"],"observed_at":obs or "","source_ids":",".join(sorted(ids)),"corroboration":stats["corroboration"]}
        built.append({"type":"Feature","id":0,"geometry":geom,"properties":props})
    built.sort(key=lambda x:x["properties"]["feature_id"])
    for i,x in enumerate(built,1):x["id"]=i
    try: now=osint._now(clock).strftime("%Y-%m-%dT%H:%M:%SZ")
    except osint.OsintError:_fail("invalid_date")
    layer={"type":"FeatureCollection","features":built,"hefesto":{"schema_version":SCHEMA_VERSION,"layer_id":layer_id,"title":title,"generated_at":now,"sources":sorted((lookup[x] for x in cited),key=lambda x:x["id"]),"limitations":list(LIMITATIONS)}}
    try:json.dumps(layer,allow_nan=False)
    except Exception:_fail("invalid_feature")
    return layer
def maplibre_fragment(layer):
    if not isinstance(layer,dict) or set(layer)!=set(LAYER_FIELDS) or layer.get("type")!="FeatureCollection" or not isinstance(layer.get("features"),list) or not isinstance(layer.get("hefesto"),dict):_fail("invalid_layer")
    meta=layer["hefesto"]
    if set(meta)!=set(LAYER_METADATA_FIELDS) or meta.get("schema_version")!=SCHEMA_VERSION or not isinstance(meta.get("layer_id"),str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,63}",meta["layer_id"]) or not osint._txt(meta.get("title")) or osint._date(meta.get("generated_at")) is None or meta.get("limitations")!=list(LIMITATIONS):_fail("invalid_layer")
    try:
        generated=osint._date(meta["generated_at"])
        inputs=[]
        if len(layer["features"])>MAX_FEATURES: _fail("invalid_layer")
        for i,feature in enumerate(layer["features"],1):
            if not isinstance(feature,dict) or set(feature)!={"type","id","geometry","properties"} or feature["type"]!="Feature" or type(feature["id"]) is not int or feature["id"]!=i: _fail("invalid_layer")
            p=feature["properties"]
            if not isinstance(p,dict) or set(p)!=set(PROPERTY_FIELDS) or not all(isinstance(v,str) for v in p.values()): _fail("invalid_layer")
            if not re.fullmatch(r"geo-[0-9a-f]{16}",p["feature_id"]): _fail("invalid_layer")
            ids=p["source_ids"].split(",") if p["source_ids"] else []
            if ids!=sorted(set(ids)): _fail("invalid_layer")
            inputs.append({"geometry":feature["geometry"],"name":p["name"],"category":p["category"],"status":p["status"],"confidence":p["confidence"],"asserted_by":p["asserted_by"],"observed_at":p["observed_at"] or None,"source_ids":ids})
        rebuilt=build_layer(meta["layer_id"],meta["title"],inputs,meta["sources"],clock=generated.timestamp)
        if rebuilt!=layer: _fail("invalid_layer")
        json.dumps(layer,allow_nan=False)
    except Exception: _fail("invalid_layer")
    lid=layer["hefesto"]["layer_id"]; geometry={"fill":"Polygon","line":"LineString","circle":"Point"}; layers=[]
    colors={"fact":"#27865c","hypothesis":"#d38b27","other":"#687385"}
    for typ in MAPLIBRE_LAYER_TYPES:
        layers.append({"id":f"{lid}-{typ}","type":typ,"source":lid,"filter":["==",["geometry-type"],geometry[typ]],"paint":{f"{typ}-color":["match",["get","status"],"fact",colors["fact"],"hypothesis",colors["hypothesis"],colors["other"]]}})
    return {"sources":{lid:{"type":"geojson","data":layer}},"layers":layers}
def tool_manifest():
    return {"schema_version":"0.1.0","id":"analysis.geoint","version":"0.1.0","description":"Capas GeoJSON trazables sin seguimiento de personas.","spdx_license":"MIT","platforms":["windows","linux","wsl","macos","android"],"dependencies":[],"inputs":[{"name":"request","type":"object","required":True,"description":"Características geográficas aportadas."}],"outputs":[{"name":"report","type":"object","required":True,"description":"Capa GeoJSON con fuentes."}],"network_requirements":{"mode":"none","hosts":[]},"hardware_requirements":{"min_ram_mb":64,"min_disk_mb":1,"gpu":"none","devices":[]},"effects":["read_only"],"permissions":[],"resource_limits":{"timeout_seconds":60,"max_memory_mb":512,"max_output_bytes":1048576,"max_processes":1},"risk_level":"medium","cancellation":{"mode":"cooperative","grace_seconds":5},"verification":{"method":"contract_test","reference":"tests/test_osint_geoint.py"},"allows_arbitrary_shell":False}
def register_tool(registry):return registry.register(tool_manifest())
