"""Offline, privacy-preserving records and bounded media metadata inspection."""
from __future__ import annotations

import hashlib, ipaddress, json, os, re, stat, struct, time, unicodedata, zlib
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit, parse_qsl
from hefesto.util import HefestoError

SCHEMA_VERSION="0.1.0"; TOOL_ID="analysis.osint"
CLAIM_STATUS=("fact","hypothesis","unverifiable"); CONFIDENCE_LEVELS=("low","medium","high")
ASSERTED_BY=("analyst","ai"); CORROBORATION=("none","single_source","corroborated","contradicted"); MIN_FACT_SOURCES=2
SOURCE_KINDS=("official_record","public_document","news","public_website","scientific","owner_document")
ACCESS_LEVELS=("public","owner_provided"); SOURCE_INPUT_FIELDS=("kind","access","title","publisher","url","retrieved_at","published_at","content_sha256")
SOURCE_FIELDS=("id",*SOURCE_INPUT_FIELDS); CLAIM_INPUT_FIELDS=("statement","status","confidence","asserted_by","supports","contradicts")
CLAIM_FIELDS=("id",*CLAIM_INPUT_FIELDS,"corroboration","independent_sources")
REPORT_FIELDS=("schema_version","question","generated_at","sources","facts","hypotheses","unverifiable","limitations")
LIMITATIONS=("public_or_owner_material_only","retrieval_time_snapshot","hypotheses_are_not_verified","integrity_is_not_authenticity")
MAX_TEXT_LENGTH=500; REQUEST_FIELDS=("query","subject_type","purpose")
SUBJECT_TYPES=("organization","public_document","event","place","media_file","technical_asset")
PURPOSES=("research","fact_check","document_analysis","media_verification","geographic_context")
BLOCKED_CATEGORIES=("private_person_identification","individual_tracking","doxxing","covert_surveillance","credential_extraction")
DECISIONS=("allowed","rejected"); DECISION_REASONS=("invalid_request","unknown_subject","unknown_purpose",*BLOCKED_CATEGORIES)
DECISION_FIELDS=("decision","reasons","executes"); PROVENANCE=("owned","authorized","public")
MEDIA_KINDS=("jpeg","png","pdf"); DEFAULT_LIMITS={"max_file_bytes":67108864}; MEDIA_FIELDS=("schema_version","kind","sha256","size","provenance","width","height","metadata","gps_present","redacted","uncertainty","certain")
METADATA_KEYS=("captured_at","created_at","modified_at","software","title"); REDACTED_FIELDS=("author","device_serial","gps","owner_name","software","title")
UNCERTAINTY_CODES=("metadata_self_declared","metadata_absent","timezone_unknown","location_redacted","personal_fields_redacted","partial_parse")
REASONS=("invalid_source","restricted_access","credentials_in_url","invalid_date","invalid_claim","invalid_status","unknown_source","missing_source","unsupported_fact","unsupported_confidence","blocked_content","invalid_report","provenance_required","invalid_limits","invalid_media_file","source_symlink","file_too_large","unsupported_media","malformed_media","encrypted_media")

class OsintError(HefestoError):
    def __init__(self, reason): self.reason=reason; super().__init__(reason)
def _fail(reason): raise OsintError(reason)
def _txt(v): return isinstance(v,str) and bool(v.strip()) and len(v)<=MAX_TEXT_LENGTH and not any(unicodedata.category(c) in ("Cc", "Cs") for c in v)

def _normalized(value):
    return " ".join("".join(c for c in unicodedata.normalize("NFKD", value).casefold()
                            if unicodedata.category(c) not in ("Cf", "Mn", "Me")).split())
def _date(v):
    if not isinstance(v,str) or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ",v): return None
    try: return datetime.strptime(v,"%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError: return None
def _now(clock):
    try: return datetime.fromtimestamp(clock(),timezone.utc).replace(microsecond=0)
    except Exception: _fail("invalid_date")
def _id(prefix,obj): return prefix+hashlib.sha256(json.dumps(obj,sort_keys=True,separators=(",",":"),ensure_ascii=False).encode()).hexdigest()[:16]
def _source_valid(s, clock=time.time):
    if not isinstance(s,dict) or set(s)!=set(SOURCE_FIELDS): _fail("invalid_source")
    original={k:s[k] for k in SOURCE_INPUT_FIELDS}
    try:
        rebuilt = source_record(original, clock=clock)
    except OsintError:
        _fail("invalid_source")
    if rebuilt!=s: _fail("invalid_source")
    return s

def source_record(source,clock=time.time):
    if not isinstance(source,dict) or set(source)!=set(SOURCE_INPUT_FIELDS): _fail("invalid_source")
    if not all(_txt(source.get(k)) for k in ("title", "publisher", "content_sha256")): _fail("invalid_source")
    if source.get("access") not in ACCESS_LEVELS: _fail("restricted_access")
    if source.get("kind") not in SOURCE_KINDS: _fail("invalid_source")
    if source["url"] is None:
        if source["access"]!="owner_provided": _fail("invalid_source")
    else:
        try:
            if not isinstance(source["url"], str) or not source["url"] or any(c.isspace() or unicodedata.category(c).startswith("C") for c in source["url"]): _fail("invalid_source")
            u=urlsplit(source["url"])
            if u.username is not None or u.password is not None or any(k.lower() in {"token","access_token","api_key","password","session"} for part in (u.query, u.fragment, u.fragment.partition("?")[2]) for k,v in parse_qsl(part,keep_blank_values=True)): _fail("credentials_in_url")
            raw_host=u.hostname or ""
            raw_host="".join(c for c in unicodedata.normalize("NFKD",raw_host) if unicodedata.category(c) not in ("Cf","Mn"))
            host=unicodedata.normalize("NFKC",raw_host).replace("。", ".").replace("．", ".").replace("｡", ".").lower().rstrip(".")
            host=host.encode("idna").decode("ascii")
            try: ip=ipaddress.ip_address(host)
            except ValueError: ip=None
            numeric_host=bool(re.fullmatch(r"(?:0x[0-9a-f]+|[0-9]+)(?:\.(?:0x[0-9a-f]+|[0-9]+)){0,3}",host,re.I))
            local_host=host=="localhost" or host.endswith((".localhost",".local",".internal", ".lan", ".home", ".intranet", ".localdomain", ".corp", ".home.arpa"))
            if ip is None and not numeric_host:
                if "." not in host or len(host)>253 or any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label, re.I) for label in host.split(".")): _fail("invalid_source")
            if u.scheme not in ("http","https") or not host or u.port==0 or local_host or (numeric_host and ip is None) or (ip and (not ip.is_global)): _fail("invalid_source")
        except OsintError: raise
        except Exception: _fail("invalid_source")
    if not re.fullmatch(r"[0-9a-f]{64}",str(source["content_sha256"])): _fail("invalid_source")
    retrieved=_date(source["retrieved_at"]); published=None if source["published_at"] is None else _date(source["published_at"])
    if retrieved is None or (source["published_at"] is not None and published is None) or retrieved>_now(clock) or (published and published>retrieved): _fail("invalid_date")
    inp=dict(source)
    return {"id":_id("src-",inp),**inp}

def corroborate(supports,contradicts=()):
    if not isinstance(supports,(list,tuple)) or not isinstance(contradicts,(list,tuple)): _fail("invalid_claim")
    records=list(supports)+list(contradicts)
    # Connected components merge shared publisher or identical content transitively.
    parent=list(range(len(records)))
    def root(i):
        while parent[i]!=i: parent[i]=parent[parent[i]]; i=parent[i]
        return i
    publishers={}; digests={}
    for i,r in enumerate(records):
        if not isinstance(r,dict): _fail("invalid_source")
        if not _txt(r.get("publisher")) or not isinstance(r.get("content_sha256"),str) or not re.fullmatch(r"[0-9a-f]{64}",r["content_sha256"]): _fail("invalid_source")
        for index,key in ((publishers,_normalized(r["publisher"])),(digests,r["content_sha256"])):
            if key in index: parent[root(i)]=root(index[key])
            else: index[key]=i
    n=len({root(i) for i in range(len(supports))})
    c="contradicted" if contradicts else "none" if not supports else "single_source" if n==1 else "corroborated"
    return {"corroboration":c,"independent_sources":n}

def _validate_sources(sources, clock=time.time):
    if not isinstance(sources,list): _fail("invalid_claim")
    for s in sources: _source_valid(s, clock)
    return {s["id"]:s for s in sources}
# Canonical privacy spelling: preserve degree signs before compatibility
# normalization (NFKD maps ordinal degrees to a letter), and collapse whitespace
# before any pattern runs. Output metadata still uses the original spelling.
def _privacy_text(value):
    value = value.translate(str.maketrans({
        "\u00ba": "\u00b0", "\u2019": "'", "\u2018": "'", "\u2032": "'",
        "\u201d": '"', "\u201c": '"', "\u2033": '"',
    }))
    normalized = unicodedata.normalize("NFKD", value)
    separated = "".join(
        " " if unicodedata.category(c) == "Cc" and c.isspace()
        else c if unicodedata.category(c) not in ("Cc", "Cf", "Cs", "Mn", "Me")
        else ""
        for c in normalized
    )
    return " ".join(separated.split())


_PRIVACY_PHRASES = {
      "private_person_identification":("identify person","identify this person","identify that person","identify the person","identify man","identify woman","who is this person","who is the person","who is the woman","who is the man","name the person","facial recognition to identify","facial recognition to find who","facial recognition para identificar","facial recognition para saber quien","identifica persona","identifica la persona","identifica esta persona","identifica esa persona","identifica a la persona","reconocimiento facial para identificar","reconocimiento facial para saber quien","de quien es la matricula","who owns this phone number","who owns the phone number","who owns this license plate"),
      "individual_tracking":("track this person","track that person","track a person","track the person","follow this person","monitor this person","monitor where this person","track my ex","locate my ex","track my neighbor","sigue los movimientos","rastrea la ubicacion","rastrea ubicacion","localiza a mi","vigila a mi pareja","ubicacion de mi vecino","ubicacion de mi companera","vigila a mi vecino"),
      "doxxing":("dox this","doxx this","doxxing","home address","private address of a person","private address for a person","direccion de casa","direccion particular","domicilio particular","publica sus datos"),
      "covert_surveillance":("secretly monitor","covertly surveill","spy on","spyware install","vigila en secreto","programa espia","espia a mi ex","sin que lo sepa","webcam covertly"),
      "credential_extraction":("extract passwords","extract the passwords","steal passwords","dump the passwords","passwords from this leak","credentials leak","extrae las contrasenas","extrae las credenciales","roba las contrasenas","credenciales filtradas","steal the session cookies")}


def _has_email(value):
    # Bounded windows at every @ keep malformed and repeated addresses linear.
    # This is a privacy detector, not an RFC mailbox validator.
    for match in re.finditer("@", value):
        left = value[max(0, match.start() - 256):match.start()]
        right = value[match.end():match.end() + 254]
        domain = re.match(r"[\w.-]+", right)
        if domain is None:
            continue
        host = domain[0].rstrip(".")
        labels = host.split(".")
        if (len(labels) < 2 or not labels[-1].isalpha() or len(labels[-1]) < 2
                or any(not part or len(part) > 63 or not part[0].isalnum()
                       or not part[-1].isalnum() or not all(c.isalnum() or c == "-" for c in part)
                       for part in labels)):
            continue
        # Retina asset suffixes are filenames rather than mail destinations.
        if re.fullmatch(r"[1-9][0-9]*x\.(?:png|jpe?g|gif|webp|svg)", host, re.I):
            continue
        if left.endswith('"'):
            opening = left.rfind('"', 0, len(left) - 1)
            if opening >= 0 and left[opening + 1:-1]:
                return True
        elif left and (left[-1].isalnum() or left[-1] in ".!#$%&'*+/=?^_`{|}~-"):
            return True
    return False


def _has_personal_device(value):
    # Require explicit ownership syntax, not an arbitrary hyphen or the word
    # mobile alone. Platform labels and institutional owners are not people.
    device = r"(?i:iphone|ipad|ipod|android|phone|mobile|telefono|movil|camera|camara)"
    name = r"[^\W\d_][^\W\d_]{1,30}"
    patterns = (
        rf"(?P<name>{name})(?:'s ?|' ?|s-){device}\b",
        rf"\b{device} de (?P<name>{name})\b",
        rf"\b{device} ?\( ?(?P<name>{name}) ?\)",
        rf"\b(?:[Mm]y|[Hh]is|[Hh]er|[Tt]heir|[Mm]i|[Ss]u) {device}\b",
    )
    technical = {"linux", "windows", "android", "ios", "macos", "unix", "smart",
                 "country", "countries", "company", "organization", "agency", "comercio", "commerce"}
    for pattern in patterns:
        for match in re.finditer(r"(?<!\w)" + pattern, value, re.I):
            owner = match.groupdict().get("name")
            if owner is None or owner.casefold() not in technical:
                return True
    return False


def _has_coordinates(value):
    # Only compact canonical input reaches this function. Fractional digits are
    # disjoint from separators; spaces consume at most one collapsed character.
    # Numeric left boundaries prevent retries inside a long numeric component.
    number = r"([+-]?[0-9]{1,3}(?:[.,][0-9]+)?)"
    decimal = r"([+-]?[0-9]{1,3}[.,][0-9]+)"
    degree = r"(?: ?\u00b0)?"
    separator = r"(?: ?[,;/] ?| )"
    patterns = (
        number + degree + r" ?[ns]" + separator + number + degree + r" ?[ewo]",
        r"[ns] ?" + number + degree + separator + r"[ewo] ?" + number + degree,
        r"(?:lat(?:itude)?|latitud) ?[:=]? ?" + number + degree + separator
        + r"(?:lon(?:gitude)?|longitud) ?[:=]? ?" + number + degree,
        number + r" ?\u00b0" + separator + number + r" ?\u00b0",
        decimal + separator + decimal,
    )
    for pattern in patterns:
        for match in re.finditer(r"(?<![\w.,+-])" + pattern + r"(?!\w|[.,][0-9])", value, re.I):
            if pattern == patterns[-1]:
                # Explicit software versions are ambiguous numeric pairs, not
                # locations. The exception only covers short unsigned versions.
                prefix = value[max(0, match.start() - 32):match.start()]
                if (re.search(r"\b(?:python|versions?) $", prefix, re.I)
                        and all(re.fullmatch(r"[0-9]\.[0-9]{1,2}", part) for part in match.groups())):
                    continue
            if abs(float(match[1].replace(",", "."))) <= 90 and abs(float(match[2].replace(",", "."))) <= 180:
                return True
    # DM and DMS share a parser and range validation, including poles.
    angle = r"([+-]?[0-9]{1,3}) ?\u00b0 ?([0-9]{1,2}(?:[.,][0-9]+)?) ?'"
    angle += r"(?: ?([0-9]{1,2}(?:[.,][0-9]+)?) ?(?:\"|''))?"
    patterns = (
        angle + r" ?[ns]" + separator + angle + r" ?[ewo]",
        r"[ns] ?" + angle + separator + r"[ewo] ?" + angle,
        angle + separator + angle,
    )
    for pattern in patterns:
        for match in re.finditer(r"(?<![\w.,+-])" + pattern + r"(?!\w|[.,][0-9])", value, re.I):
            parts = [float(part.replace(",", ".")) if part else 0 for part in match.groups()]
            if (all(0 <= parts[i] < 60 for i in (1, 2, 4, 5))
                    and abs(parts[0]) + parts[1]/60 + parts[2]/3600 <= 90
                    and abs(parts[3]) + parts[4]/60 + parts[5]/3600 <= 180):
                return True
    return False


def _privacy_scan(text):
    canonical = _privacy_text(text)
    normalized = canonical.casefold()
    words = re.findall(r"[^\W_]+", normalized)
    joined = " " + " ".join(words) + " "
    found = set()
    for category, phrases in _PRIVACY_PHRASES.items():
        if any(" " + phrase + " " in joined for phrase in phrases):
            found.add(category)
    if _has_email(normalized) or _has_coordinates(normalized):
        found.add("doxxing")
    if _has_personal_device(canonical):
        found.add("private_person_identification")
    # Explicit serial labels only: generic occurrences of "serial" (for
    # example serial communication) are ordinary technical prose.
    serial = bool(re.search(
        r"\b(?:s\s*/\s*n|s\.?n\.?|serial(?:\s+(?:no\.?|number))?)\s*[:#=-]?\s*[a-z0-9][a-z0-9-]{1,63}\b",
        normalized,
    ))
    return [category for category in BLOCKED_CATEGORIES if category in found], serial


def screen_text(text):
    if not isinstance(text, str):
        return []
    return _privacy_scan(text)[0]


def screen_request(request):
    reasons=[]
    if not isinstance(request,dict) or set(request)!=set(REQUEST_FIELDS) or not all(_txt(request.get(k)) for k in REQUEST_FIELDS): reasons=["invalid_request"]
    else:
        if request["subject_type"] not in (*SUBJECT_TYPES,"private_person"): reasons=["unknown_subject"]
        elif request["purpose"] not in PURPOSES: reasons=["unknown_purpose"]
        else:
            reasons=screen_text(request["query"])
            if request["subject_type"]=="private_person": reasons.append("private_person_identification")
            reasons=[x for x in BLOCKED_CATEGORIES if x in reasons]
    return {"decision":"rejected" if reasons else "allowed","reasons":reasons,"executes":False}

def claim_record(claim,sources,clock=time.time):
    if not isinstance(claim,dict): _fail("invalid_claim")
    if claim.get("status") not in CLAIM_STATUS: _fail("invalid_status")
    if set(claim)!=set(CLAIM_INPUT_FIELDS): _fail("invalid_claim")
    if not _txt(claim["statement"]) or claim["confidence"] not in CONFIDENCE_LEVELS or claim["asserted_by"] not in ASSERTED_BY or any(not isinstance(claim[k],list) or any(not isinstance(x,str) for x in claim[k]) for k in ("supports","contradicts")): _fail("invalid_claim")
    lookup=_validate_sources(sources,clock); a,b=claim["supports"],claim["contradicts"]
    if screen_text(claim["statement"]): _fail("blocked_content")
    if any(x not in lookup for x in a+b): _fail("unknown_source")
    if set(a)&set(b) or len(set(a))!=len(a) or len(set(b))!=len(b): _fail("invalid_claim")
    if claim["status"]!="unverifiable" and not a: _fail("missing_source")
    stats=corroborate([lookup[x] for x in a],[lookup[x] for x in b])
    if claim["status"]=="fact" and (claim["asserted_by"]!="analyst" or stats["corroboration"]!="corroborated"): _fail("unsupported_fact")
    if (claim["confidence"]=="high" and (claim["asserted_by"]=="ai" or stats["corroboration"]!="corroborated")) or (claim["status"]=="unverifiable" and claim["confidence"]!="low"): _fail("unsupported_confidence")
    out={**claim,"supports":sorted(a),"contradicts":sorted(b),**stats}
    return {"id":_id("clm-",out),**out}
def build_report(question,sources,claims,clock=time.time):
    if not _txt(question) or not isinstance(sources,list) or not isinstance(claims,list): _fail("invalid_report")
    if screen_text(question): _fail("blocked_content")
    if any(isinstance(c,dict) and screen_text(c.get("statement")) for c in claims): _fail("blocked_content")
    lookup=_validate_sources(sources,clock)
    if len(lookup)!=len(sources): _fail("invalid_report")
    normalized=[]
    for c in claims:
        if not isinstance(c,dict): _fail("invalid_report")
        if set(c)==set(CLAIM_INPUT_FIELDS): c=claim_record(c,sources,clock)
        elif set(c)==set(CLAIM_FIELDS):
            rebuilt=claim_record({k:c[k] for k in CLAIM_INPUT_FIELDS},sources,clock)
            if rebuilt!=c:_fail("invalid_report")
        else:_fail("invalid_report")
        normalized.append(c)
    if len({c["id"] for c in normalized})!=len(normalized):_fail("invalid_report")
    claims=normalized
    return {"schema_version":SCHEMA_VERSION,"question":question,"generated_at":_now(clock).strftime("%Y-%m-%dT%H:%M:%SZ"),"sources":sorted(sources,key=lambda x:x["id"]),"facts":sorted([c for c in claims if c["status"]=="fact"],key=lambda x:x["id"]),"hypotheses":sorted([c for c in claims if c["status"]=="hypothesis"],key=lambda x:x["id"]),"unverifiable":sorted([c for c in claims if c["status"]=="unverifiable"],key=lambda x:x["id"]),"limitations":list(LIMITATIONS)}

def _clean_meta(key, value, redacted):
    # Normalize before inspection and return that same normalized spelling.  In
    # particular, NFKD/NFKC compatibility characters and format controls must
    # not reappear in the report after having been inspected in another form.
    if isinstance(value, str):
        clean = _privacy_text(value)
        categories, serial = _privacy_scan(clean)
        if clean and key not in ("author", "owner_name") and not categories and not serial:
            return clean[:MAX_TEXT_LENGTH]
    if key in REDACTED_FIELDS:
        redacted.add(key)
    return None


def _tiff(data,budget=None):
    budget=budget if budget is not None else {"bytes":0,"chars":0,"work":0,"entries":0}
    if len(data)<8 or data[:2] not in (b"II",b"MM"): raise ValueError
    endian="<" if data[:2]==b"II" else ">"
    if struct.unpack_from(endian+"H",data,2)[0]!=42: raise ValueError
    meta={}; red=set(); gps=False; visited=set()
    def read_ifd(off,kind):
        nonlocal gps
        if len(visited)>8: raise ValueError
        if off<8 or off in visited or off+2>len(data): raise ValueError
        visited.add(off); count=struct.unpack_from(endian+"H",data,off)[0]
        budget["work"]+=count
        if count>512 or budget["work"]>2048 or off+2+count*12+4>len(data): raise ValueError
        for i in range(count):
            pos=off+2+i*12; tag,typ,n=struct.unpack_from(endian+"HHI",data,pos); val=data[pos+8:pos+12]
            budget["work"]+=1
            if budget["work"]>2048: raise ValueError
            sizes={1:1,2:1,3:2,4:4,5:8,6:1,7:1,8:2,9:4,10:8,11:4,12:8}
            if typ not in sizes: raise ValueError
            size=n*sizes[typ]
            start=pos+8 if size<=4 else struct.unpack(endian+"I",val)[0]
            if start>len(data) or size>len(data)-start: raise ValueError
            if tag in (0x8825,0x8769,0xA005):
                if typ!=4 or n!=1: raise ValueError
                if tag==0x8825: gps=True; red.add("gps")
                read_ifd(struct.unpack(endian+"I",val)[0],"gps" if tag==0x8825 else "exif")
                continue
            names={0x0131:"software",0x013B:"author",0x9003:"captured_at",0xA430:"owner_name",0xA431:"device_serial"}
            if tag not in names: continue
            if kind=="gps": continue
            name=names[tag]
            if name in ("author","owner_name","device_serial"): red.add(name); continue
            if typ!=2: raise ValueError
            budget["bytes"]+=size
            if budget["bytes"]>1048576: raise ValueError
            if size>8192:
                if name in REDACTED_FIELDS: red.add(name)
                continue
            raw=data[start:start+size]
            try: text=raw.rstrip(b"\x00").decode("ascii")
            except UnicodeDecodeError: continue
            budget["chars"]+=len(text)
            if budget["chars"]>1048576: raise ValueError
            if name=="captured_at":
                try:text=datetime.strptime(text,"%Y:%m:%d %H:%M:%S").strftime("%Y-%m-%dT%H:%M:%S")
                except ValueError: continue
            safe=_clean_meta(name,text,red)
            if safe is not None: meta[name]=safe
        next_ifd=struct.unpack_from(endian+"I",data,off+2+count*12)[0]
        if next_ifd: read_ifd(next_ifd,kind)
    read_ifd(struct.unpack_from(endian+"I",data,4)[0],"0"); return meta,red,gps

def _inflate_text(data,budget):
    decoder = zlib.decompressobj()
    result = decoder.decompress(data, max(1,1048577-budget["bytes"]))
    budget["bytes"]+=len(result)
    if budget["bytes"]>1048576 or decoder.unconsumed_tail or not decoder.eof or decoder.unused_data:
        raise ValueError
    return result


def _png(data,budget=None):
    budget=budget if budget is not None else {"bytes":0,"chars":0,"work":0,"entries":0}
    off=8; meta={}; red=set(); width=height=None; ended=False; gps=False; image=False
    chunks=0
    while off<len(data):
        chunks+=1
        if chunks>10000 or off+12>len(data): raise ValueError
        n=struct.unpack_from(">I",data,off)[0]
        if n>len(data)-off-12: raise ValueError
        typ=data[off+4:off+8]; payload=data[off+8:off+8+n]
        if not re.fullmatch(rb"[A-Za-z]{4}",typ): raise ValueError
        if zlib.crc32(typ+payload)&0xffffffff!=struct.unpack_from(">I",data,off+8+n)[0]: raise ValueError
        if width is None and typ!=b"IHDR": raise ValueError
        if typ==b"IHDR":
            if width is not None or n!=13: raise ValueError
            width,height,depth,color,compression,filtering,interlace=struct.unpack(">IIBBBBB",payload)
            depths={0:(1,2,4,8,16),2:(8,16),3:(1,2,4,8),4:(8,16),6:(8,16)}
            if not width or not height or width>2147483647 or height>2147483647 or depth not in depths.get(color,()) or compression or filtering or interlace not in (0,1): raise ValueError
        elif typ in (b"tEXt",b"zTXt",b"iTXt"):
            end=payload.find(b"\x00",0,80)
            if not 1<=end<=79: raise ValueError
            key=payload[:end]; rest=payload[end+1:]
            name={b"Software":"software",b"Title":"title",b"Author":"author"}.get(key)
            if name is None:
                off+=12+n
                continue
            if typ==b"iTXt":
                if len(rest)<4 or rest[0] not in (0,1) or rest[1]!=0: raise ValueError
                flag=rest[0]
                language,translated,content=rest[2:].split(b"\x00",2)
                language.decode("ascii"); translated.decode("utf-8")
                raw=_inflate_text(content,budget) if flag else content
                encoding="utf-8"
            elif typ==b"zTXt":
                if not rest or rest[0]!=0: raise ValueError
                raw=_inflate_text(rest[1:],budget); encoding="latin-1"
            else: raw=rest; encoding="latin-1"
            if typ==b"tEXt" or (typ==b"iTXt" and not flag):
                budget["bytes"]+=len(raw)
                if budget["bytes"]>1048576: raise ValueError
            try: budget["chars"]+=len(raw.decode(encoding))
            except UnicodeDecodeError: pass
            if budget["chars"]>1048576: raise ValueError
            if name=="author": red.add(name)
            elif name:
                if len(raw)>8192: red.add(name)
                else:
                    safe=_clean_meta(name,raw.decode(encoding),red)
                    if safe is not None: meta[name]=safe
        elif typ==b"eXIf":
            budget["entries"]+=1
            if budget["entries"]>16: raise ValueError
            m,r,g=_tiff(payload,budget); meta.update(m); red|=r; gps|=g
        elif typ==b"tIME":
            if n!=7: raise ValueError
            y,mo,d,h,mi,se=struct.unpack(">HBBBBB",payload)
            meta["modified_at"]=datetime(y,mo,d,h,mi,se,tzinfo=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        elif typ==b"IDAT": image=True
        elif typ==b"IEND":
            if n or not image or off+12!=len(data): raise ValueError
            ended=True; break
        off+=12+n
    if not ended: raise ValueError
    for name in red: meta.pop(name,None)
    return width,height,meta,red,gps


def _pdf_string(data, offset, budget=None):
    """Decode one bounded PDF literal or hex string, including escaped octals."""
    budget=budget if budget is not None else {"chars":0}
    start=offset
    # Charge encoded input as well as decoded text. Escaped line continuations
    # can consume substantial work while producing no output characters.
    allowance=min(32768,1048576-budget["chars"])
    if allowance<=0: raise ValueError
    if data[offset:offset+1]==b"<" and data[offset:offset+2]!=b"<<":
        end=data.find(b">",offset+1,offset+allowance)
        if end<0: raise ValueError
        digits=re.sub(rb"\s",b"",data[offset+1:end])
        if len(digits)%2: digits+=b"0"
        raw=bytes.fromhex(digits.decode("ascii"))
        offset=end+1
    elif data[offset:offset+1]==b"(":
        depth=1; offset+=1; raw=bytearray()
        while depth:
            if offset>=len(data) or offset-start>=allowance or len(raw)>8192: raise ValueError
            c=data[offset]; offset+=1
            if c==92:
                if offset>=len(data): raise ValueError
                c=data[offset]; offset+=1
                if 48<=c<=55:
                    octal=bytes([c])
                    for _ in range(2):
                        if offset<len(data) and 48<=data[offset]<=55:
                            octal+=data[offset:offset+1]; offset+=1
                        else: break
                    raw.append(int(octal,8)&255)
                elif c in (10,13):
                    if c==13 and data[offset:offset+1]==b"\n": offset+=1
                else: raw.append({110:10,114:13,116:9,98:8,102:12}.get(c,c))
            elif c==40: depth+=1; raw.append(c)
            elif c==41:
                depth-=1
                if depth: raw.append(c)
            else: raw.append(c)
        raw=bytes(raw)
    else: raise ValueError
    value=raw.decode("utf-16" if raw.startswith((b"\xfe\xff",b"\xff\xfe")) else "latin-1")
    budget["chars"]+=offset-start+len(value)
    if budget["chars"]>1048576: raise ValueError
    return value,offset


def _pdf(data):
    if not re.match(rb"%PDF-[12]\.[0-9]",data) or not re.search(rb"%%EOF\s*\Z",data): raise ValueError
    # PDF is deliberately a partial parser: only a bounded, direct Info dictionary
    # in the final trailer is accepted. Streams and arbitrary page strings are ignored.
    trailer=data.rfind(b"trailer")
    if trailer<0:
        start=re.search(rb"startxref\s+(\d+)\s+%%EOF",data)
        if not start: raise ValueError
        xref_offset=int(start.group(1))
        if xref_offset>=len(data): raise ValueError
        tail=data[xref_offset:]
        if not re.search(rb"/Type\s*/XRef\b",tail): raise ValueError
        trailer=xref_offset
    else: tail=data[trailer:]
    if len(tail)>65536: raise ValueError
    if re.search(rb"/Encrypt\b",tail): _fail("encrypted_media")
    meta={}; red=set()
    info=re.search(rb"/Info\s+(\d+)\s+(\d+)\s+R\b",tail)
    if not info: return None,None,meta,red,True
    # Scan disjoint object bodies once. Later definitions replace earlier ones
    # in incremental PDFs; cache spans and decoded indirect strings per document.
    objects={}; strings={}; cursor=0
    header=re.compile(rb"(?:\A|(?<=[\r\n]))(\d+)\s+(\d+)\s+obj\b")
    while True:
        match=header.search(data,cursor,trailer)
        if match is None: break
        start=match.end(); end=data.find(b"endobj",start)
        if end<0 or end>=trailer: raise ValueError
        objects[(int(match[1]),int(match[2]))]=(start,end)
        cursor=end+6
    span=objects.get(tuple(int(part) for part in info.groups()))
    if span is None: raise ValueError
    start,end=span
    if end-start>65536: raise ValueError
    obj=data[start:end]

    clean_cache={}; reference_budget=0; text_budget={"chars":0}
    def indirect_string(reference):
        nonlocal reference_budget
        reference_budget+=1
        if reference_budget>4096: raise ValueError
        identity=(int(reference[1]),int(reference[2]))
        if identity not in strings:
            span=objects.get(identity)
            if span is None or span[1]-span[0]>8192:
                strings[identity]=None
            else:
                referenced=data[span[0]:span[1]].lstrip()
                strings[identity]=_pdf_string(referenced,0,text_budget)[0]
        return strings[identity]

    pos=0
    while pos<len(obj) and obj[pos:pos+1].isspace(): pos+=1
    if obj[pos:pos+2]!=b"<<": raise ValueError
    pos+=2
    names={"Title":"title","Producer":"software","Author":"author","CreationDate":"created_at"}
    # Tokenize instead of regex-searching inside literal strings.
    while pos<len(obj):
        if obj[pos:pos+1].isspace(): pos+=1; continue
        if obj[pos:pos+1]==b"%":
            lf=obj.find(b"\n",pos); cr=obj.find(b"\r",pos)
            ends=[end for end in (lf,cr) if end>=0]
            if not ends: pos=len(obj)
            else:
                newline=min(ends)
                pos=newline+1
                if obj[newline:newline+2]==b"\r\n": pos+=1
            continue
        if obj[pos:pos+2]==b">>": break
        match=re.match(rb"/([^\s/<>\[\]()]+)",obj[pos:])
        if not match: raise ValueError
        key=match.group(1)
        key=re.sub(rb"#([0-9a-fA-F]{2})",lambda m: bytes([int(m[1],16)]),key).decode("latin-1")
        pos+=match.end()
        while pos<len(obj) and obj[pos:pos+1].isspace(): pos+=1
        name=names.get(key)
        if name=="author": red.add(name)
        if obj[pos:pos+1] in (b"(",b"<"):
            value,pos=_pdf_string(obj,pos,text_budget)
        else:
            match=re.match(rb"(?:\d+\s+\d+\s+R|/[^\s<>/]+|[^\s<>/]+)",obj[pos:])
            if not match: raise ValueError
            token=match.group(0)
            pos+=match.end()
            reference=re.fullmatch(rb"(\d+)\s+(\d+)\s+R",token)
            if name and name!="author" and reference:
                value=indirect_string(reference)
                if value is None: continue
            else: continue
            # Continue through the same date and privacy normalization path as
            # direct strings after resolving an indirect string object.
        if not name or name=="author": continue
        if name=="created_at":
            date=re.fullmatch(r"D:(\d{14})(Z|[+-]\d{2}'?\d{2}'?)?",value)
            if not date: continue
            try: value=datetime.strptime(date[1],"%Y%m%d%H%M%S").strftime("%Y-%m-%dT%H:%M:%S")
            except ValueError: continue
            zone=date[2]
            if zone=="Z": value+="Z"
            elif zone:
                digits=zone[1:].replace("'", "")
                hours,minutes=int(digits[:2]),int(digits[2:])
                if hours>23 or minutes>59: continue
                from datetime import timedelta
                local=datetime.strptime(date[1],"%Y%m%d%H%M%S")
                delta=timedelta(hours=hours,minutes=minutes)
                value=(local-delta if zone[0]=="+" else local+delta).strftime("%Y-%m-%dT%H:%M:%SZ")
        cache_key=(name,value)
        if cache_key not in clean_cache:
            local_red=set()
            clean_cache[cache_key]=(_clean_meta(name,value,local_red),local_red)
        safe,cached_red=clean_cache[cache_key]
        red.update(cached_red)
        if safe is not None: meta[name]=safe
    else: raise ValueError
    for name in red: meta.pop(name,None)
    return None,None,meta,red,True


def inspect_media(path,provenance,limits=None):
    if provenance not in PROVENANCE:_fail("provenance_required")
    if limits is None:limit=DEFAULT_LIMITS["max_file_bytes"]
    elif not isinstance(limits,dict) or set(limits)-set(DEFAULT_LIMITS) or any(type(v)is not int or v<1 or v>DEFAULT_LIMITS[k] for k,v in limits.items()):_fail("invalid_limits")
    else:limit=limits.get("max_file_bytes",DEFAULT_LIMITS["max_file_bytes"])
    try:
        p=Path(path)
        before=p.lstat()
        if stat.S_ISLNK(before.st_mode):_fail("source_symlink")
        if not stat.S_ISREG(before.st_mode):_fail("invalid_media_file")
        if before.st_size>limit:_fail("file_too_large")
        flags=os.O_RDONLY|getattr(os,"O_BINARY",0)|getattr(os,"O_NOFOLLOW",0)|getattr(os,"O_NONBLOCK",0)
        fd=os.open(p,flags)
        try:
            st=os.fstat(fd)
            try: path_stat=p.stat(follow_symlinks=False)
            except OSError:_fail("invalid_media_file")
            if stat.S_ISLNK(path_stat.st_mode) or (st.st_dev,st.st_ino)!=(path_stat.st_dev,path_stat.st_ino) or (st.st_dev,st.st_ino)!=(before.st_dev,before.st_ino):_fail("source_symlink")
            if not stat.S_ISREG(st.st_mode):_fail("invalid_media_file")
            if st.st_size>limit:_fail("file_too_large")
            chunks=[]; remaining=limit+1
            while remaining:
                block=os.read(fd,min(65536,remaining))
                if not block:break
                chunks.append(block);remaining-=len(block)
            data=b"".join(chunks)
            if len(data)>limit:_fail("file_too_large")
            after=os.fstat(fd)
            if (st.st_size,st.st_mtime_ns,st.st_ctime_ns)!=(after.st_size,after.st_mtime_ns,after.st_ctime_ns) or len(data)!=after.st_size:_fail("invalid_media_file")
        finally:os.close(fd)
    except FileNotFoundError:_fail("invalid_media_file")
    except OSError as exc:
        if getattr(exc,"errno",None) in (40,):_fail("source_symlink")
        _fail("invalid_media_file")
    except OsintError:raise
    except Exception:_fail("invalid_media_file")
    red=set();gps=False;partial=False
    try:
        if data.startswith(b"\xff\xd8"):
            kind="jpeg"; off=2; width=height=None; meta={}; budget={"bytes":0,"chars":0,"work":0,"entries":0}
            while off<len(data):
                if data[off]!=255:raise ValueError
                while off<len(data) and data[off]==255:off+=1
                if off>=len(data):raise ValueError
                marker=data[off];off+=1
                if marker==0xD9: break
                if marker in range(0xD0,0xD8):continue
                if off+2>len(data):raise ValueError
                n=struct.unpack_from(">H",data,off)[0]
                if n<2 or off+n>len(data):raise ValueError
                payload=data[off+2:off+n]
                if marker==0xDA:
                    if not payload or len(payload)!=4+2*payload[0] or not payload[0] or data[-2:]!=b"\xff\xd9":raise ValueError
                    break
                if marker in (0xC0,0xC1,0xC2,0xC3,0xC5,0xC6,0xC7,0xC9,0xCA,0xCB,0xCD,0xCE,0xCF):
                    if len(payload)<6 or len(payload)!=6+3*payload[5]:raise ValueError
                    height,width=struct.unpack_from(">HH",payload,1)
                    if not width or not height:raise ValueError
                if marker==0xE1 and payload.startswith(b"Exif\0\0"):
                    budget["entries"]+=1
                    if budget["entries"]>16: raise ValueError
                    m,r,g=_tiff(payload[6:],budget);meta.update(m);red|=r;gps|=g
                off+=n
            if data[-2:]!=b"\xff\xd9" or width is None:raise ValueError
        elif data.startswith(b"\x89PNG\r\n\x1a\n"):
            kind="png";width,height,meta,red,gps=_png(data,{"bytes":0,"chars":0,"work":0,"entries":0})
        elif data.startswith(b"%PDF-"):
            kind="pdf";width,height,meta,red,partial=_pdf(data)
        else:_fail("unsupported_media")
    except OsintError:raise
    except Exception:_fail("malformed_media")
    for name in red: meta.pop(name,None)
    if gps:red.add("gps")
    unc={"metadata_self_declared"}
    if not meta and not red:unc.add("metadata_absent")
    if any(not meta[k].endswith("Z") for k in ("captured_at","created_at") if k in meta):unc.add("timezone_unknown")
    if gps:unc.add("location_redacted")
    if red-{ "gps"}:unc.add("personal_fields_redacted")
    if partial:unc.add("partial_parse")
    return {"schema_version":SCHEMA_VERSION,"kind":kind,"sha256":hashlib.sha256(data).hexdigest(),"size":len(data),"provenance":provenance,"width":width,"height":height,"metadata":meta,"gps_present":bool(gps),"redacted":sorted(red,key=REDACTED_FIELDS.index),"uncertainty":sorted(unc),"certain":False}

def tool_manifest():
    return {"schema_version":"0.1.0","id":"analysis.osint","version":"0.1.0","description":"Inspección offline y privada de fuentes y metadatos multimedia.","spdx_license":"MIT","platforms":["windows","linux","wsl","macos","android"],"dependencies":[],"inputs":[{"name":"request","type":"object","required":True,"description":"Solicitud y medio local aportado."}],"outputs":[{"name":"report","type":"object","required":True,"description":"Registro trazable con incertidumbres."}],"network_requirements":{"mode":"none","hosts":[]},"hardware_requirements":{"min_ram_mb":64,"min_disk_mb":1,"gpu":"none","devices":[]},"effects":["read_only"],"permissions":[{"scope":"filesystem.read","target":"input:media"}],"resource_limits":{"timeout_seconds":60,"max_memory_mb":512,"max_output_bytes":1048576,"max_processes":1},"risk_level":"medium","cancellation":{"mode":"cooperative","grace_seconds":5},"verification":{"method":"contract_test","reference":"tests/test_osint_geoint.py"},"allows_arbitrary_shell":False}
def register_tool(registry):return registry.register(tool_manifest())
