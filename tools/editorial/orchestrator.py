#!/usr/bin/env python3
"""Durable editorial supervisor. Reuses existing workflows; never posts directly.

A discovery candidate is not a reviewed article. Missing editorial approval,
credentials, or an ambiguous receipt are explicit states, never simulated success.
"""
from __future__ import annotations
import argparse
import base64
import hashlib
import html
import time
import json
import os
import re
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
BOGOTA = ZoneInfo("America/Bogota")
REPO = "willsonballesteros-ui/colombia-al-dia"
MYCAR = "willsonballesteros-ui/mycar-al-dia"
BRANDS = {"orbiuno": 6, "mycar": 5}
LIMITS = {"discovery": 2, "production": 3, "verify": 3, "instagram-orbiuno": 3, "reconcile-orbiuno": 3, "instagram-mycar": 3}
WORKFLOWS = {
    "discovery": (REPO, "editorial-internacional.yml"),
    "production": (REPO, "editorial-production.yml"),
    "verify": (REPO, "orbiuno-verify-existing.yml"),
    "instagram-orbiuno": (REPO, "orbiuno-publicar-verificado.yml"),
    "reconcile-orbiuno": (REPO, "orbiuno-publicar-verificado.yml"),
    "instagram-mycar": (MYCAR, "publish-mycar-daily.yml"),
}
ACTIVE = {"queued", "in_progress", "waiting", "requested", "pending", "action_required"}

def read(path):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None

def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)

def now_local():
    return datetime.now(BOGOTA)

def window(now):
    minute = now.hour * 60 + now.minute
    if 360 <= minute < 960:
        return now.date().isoformat(), "0800", minute - 360
    if 960 <= minute < 1440:
        return now.date().isoformat(), "1800", minute - 960
    return None

def canonical(url):
    try:
        p = urlsplit(url)
        if p.scheme != "https" or not p.hostname or p.username or p.password or p.path in ("", "/"):
            return ""
        q = [(k,v) for k,v in parse_qsl(p.query) if not k.lower().startswith("utm_") and k.lower() not in {"fbclid","gclid"}]
        return urlunsplit(("https", p.netloc.lower().removeprefix("www."), p.path.rstrip("/"), urlencode(sorted(q)), ""))
    except (TypeError, ValueError, AttributeError):
        return ""

def reviewed_item(item):
    if not isinstance(item, dict):
        return False
    url = item.get("url")
    return bool(canonical(url) and item.get("originalArticleReviewed") is True
                and isinstance(item.get("originalArticleTextEs"), str)
                and len(item["originalArticleTextEs"].strip()) >= 640
                and item.get("originalArticleSourceUrls") == [url]
                and item.get("photoMatchReviewed") is True
                and (item.get("photoCommonsTitle") or item.get("alternatePhoto"))
                and item.get("photoCaption") and item.get("title") and item.get("source"))

def reviewed_pool(doc, brand, day, slot, historical=()):
    if not isinstance(doc, dict) or doc.get("brand") != brand.upper() or doc.get("editionDate") != day:
        return []
    if doc.get("editionSlot") != slot[:2]+":"+slot[2:] or doc.get("sourceOnly") is not False or doc.get("editorialApproved") is not True:
        return []
    primary, reserves = doc.get("news"), doc.get("reserveNews", [])
    if not isinstance(primary, list) or len(primary) != BRANDS[brand] or not isinstance(reserves, list):
        return []
    seen = {canonical(x) for x in historical}
    pool = []
    for item in primary + reserves[:12]:
        if reviewed_item(item) and canonical(item["url"]) not in seen:
            seen.add(canonical(item["url"]))
            pool.append(item)
    return pool

def history(root, brand, day, slot):
    if brand == "orbiuno":
        data = read(root/"noticias.json") or {}
        return [s["url"] for n in data.get("news", []) if not (n.get("date")==day and str(n.get("editionSlot","")).replace(":","")==slot)
                for s in n.get("sources", []) if isinstance(s, dict) and s.get("url")]
    data = read(root/"data/mycar-noticias.json") or {}
    return [n["source_url"] for e in data.get("editions", []) if e.get("edition_id") != f"MYCAR-{day}-{slot}"
            for n in e.get("items", []) if n.get("source_url")]

def inspect_media(root, brand, day, slot):
    folder = root/"media"/day/f"edicion-{slot}-{brand}"
    manifest = read(folder/f"{brand}_manifest.json")
    qa = read(folder/"qa.json")
    n = BRANDS[brand]
    if not isinstance(manifest, dict) or not isinstance(qa, dict) or qa.get("readyForWebSync") is not True:
        return None
    m = manifest
    if (m.get("brand") != brand or m.get("edition") != day or m.get("slot") != slot[:2]+":"+slot[2:]
        or any(m.get(k) != n for k in ("newsCount","imagesCount","logosCount","fullNewsAudioFiles"))
        or m.get("voice") != "es-CO-SalomeNeural" or m.get("voiceSpeed") != 1.25
        or not re.fullmatch(r"[a-f0-9]{64}", str(m.get("sha256","")))):
        return None
    sources, credits = m.get("sourceUrls", []), m.get("photoCredits", [])
    if len(sources) != n or len({canonical(s) for s in sources}) != n or not all(canonical(s) for s in sources):
        return None
    if len(credits)!=n or not all(c.get("rightsVerified") is True and c.get("author") and c.get("license") and c.get("source") for c in credits):
        return None
    expected = f"{brand.upper()}_{day}_{slot}_{n}_NOTICIAS.mp4"
    if m.get("video") != expected or not (folder/expected).is_file():
        return None
    with (folder/expected).open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != m["sha256"]:
            return None
    if qa.get("brands", {}).get(brand, {}).get("sha256") != m["sha256"]:
        return None
    return m

def verify_web(root, brand, day, slot, manifest):
    """Check exact public files using the existing ORBIUNO HTTP verifier."""
    from scripts.verify_public_edition import fetch
    folder=Path("media")/day/f"edicion-{slot}-{brand}"
    page=f"{brand}-{day}-{slot}.html"
    deadline=time.monotonic()+100
    resources=[(page,"text/html",None),((folder/manifest["video"]).as_posix(),"video/",manifest["sha256"])]
    for i in range(1,BRANDS[brand]+1):
        for name,mime in ((f"{brand}-noticia-{i:02d}.mp3","audio/"),(f"foto-{brand}-{i:02d}.jpg","image/"),(f"{brand}-logo-{i:02d}.png","image/")):
            local=root/folder/name
            if not local.is_file(): raise ValueError("LOCAL_RESOURCE_MISSING")
            resources.append(((folder/name).as_posix(),mime,hashlib.sha256(local.read_bytes()).hexdigest()))
    for path,mime,digest in resources:
        if time.monotonic()>deadline: raise TimeoutError("WEB_CHECK_TIMEOUT")
        body=fetch(path,mime,digest)
        if mime=="text/html":
            text=html.unescape(body.decode("utf-8"))
            if not all(u in text for u in manifest["sourceUrls"]):
                raise ValueError("PUBLIC_SOURCES_MISMATCH")
            if not all(f"{brand}-noticia-{i:02d}.mp3" in text for i in range(1,BRANDS[brand]+1)):
                raise ValueError("PUBLIC_AUDIO_LINKS_MISSING")
    site = "https://colombia-al-dia.pages.dev/"
    proof = {"sha256": manifest["sha256"], "resources": len(resources), "url": site + page,
             "verifiedAt": now_local().isoformat()}
    if brand == "mycar":
        from scripts.verify_mycar_portal import PORTAL, verify_portal
        feed = json.loads(fetch("data/mycar-noticias.json", "application/json", None))
        edition_id = f"MYCAR-{day}-{slot}"
        found = [e for e in feed["editions"] if e.get("edition_id") == edition_id]
        if len(found) != 1 or found[0].get("video_url") != site + resources[1][0]:
            raise ValueError("MYCAR_FEED_EDITION_MISMATCH")
        items = found[0]["items"]
        if [item.get("source_url") for item in items] != manifest["sourceUrls"]:
            raise ValueError("MYCAR_FEED_SOURCES_MISMATCH")
        verify_portal(site + page, items, site + resources[1][0], [site + path for path, _, _ in resources[2:]])
        proof.update(readerPortal=PORTAL, feedEditionId=edition_id)
    return proof


def proof_matches(brand, proof, manifest, day, slot):
    if not isinstance(proof, dict) or proof.get("sha256") != manifest["sha256"]:
        return False
    if proof.get("resources") != 2 + 3 * BRANDS[brand]:
        return False
    return brand != "mycar" or (proof.get("readerPortal") == "https://busco-autos.pages.dev/noticias/"
                                 and proof.get("feedEditionId") == f"MYCAR-{day}-{slot}")

def receipt_state(receipt, sha, known=True):
    if not known:
        return "RECEIPT_UNAVAILABLE"
    if receipt is None:
        return "NOT_SENT"
    if not isinstance(receipt,dict):
        return "RECONCILE"
    if receipt.get("state") == "published":
        valid_id = str(receipt.get("id","")).isdigit()
        if not valid_id or not sha or receipt.get("sha256") != sha:
            return "RECONCILE"
        link = receipt.get("permalink") or receipt.get("url") or ""
        if receipt.get("account") == "resumen.noticias":
            link = link.replace("instagram.com/resumen.noticias/reel/", "instagram.com/reel/", 1)
        return "PUBLISHED" if re.fullmatch(r"https://(?:www\.)?instagram\.com/(?:reel|p)/[\w-]+/?",link) else "PUBLISHED_LINK_PENDING"
    # A prior reservation, error or unknown result is never permission to retry a POST.
    return "RECONCILE"

def gh(args, repo=REPO, json_output=True):
    env = os.environ.copy()
    if repo == MYCAR:
        token = env.get("MYCAR_ORCHESTRATOR_TOKEN")
        if not token:
            raise RuntimeError("MYCAR_CROSS_REPO_UNCONFIGURED")
        env["GH_TOKEN"] = token
    r = subprocess.run(["gh", *args], text=True, capture_output=True, timeout=35, env=env)
    if r.returncode:
        raise RuntimeError("GITHUB_API_UNAVAILABLE")
    return json.loads(r.stdout) if json_output else None

def remote_mycar_receipt(day, slot):
    if not os.environ.get("MYCAR_ORCHESTRATOR_TOKEN"):
        return None, False
    try:
        gh(["api",f"repos/{MYCAR}"],MYCAR)
        path = f"publication-ledger/MYCAR-{day}-{slot}.json"
        # List directory first so a missing edition differs from a failed authorization.
        entries = gh(["api",f"repos/{MYCAR}/contents/publication-ledger?ref=main"],MYCAR)
        if not any(x.get("path")==path for x in entries):
            return None, True
        f = gh(["api",f"repos/{MYCAR}/contents/{path}?ref=main"],MYCAR)
        return json.loads(base64.b64decode(f["content"])), True
    except (RuntimeError, ValueError, KeyError, subprocess.SubprocessError):
        return None, False

def local_orbiuno_receipt(root, day, slot):
    doc = read(root/"editions"/"publication-ledger"/f"{day}-{slot}.json")
    if doc is None:
        return None
    receipt = doc.get("orbiuno") if isinstance(doc, dict) else doc
    if isinstance(receipt, dict) and receipt.get("state") == "published_link_pending":
        return {**receipt, "state": "published"}
    return receipt

def active_or_recent(stage, now):
    repo, name = WORKFLOWS[stage]
    result = gh(["api",f"repos/{repo}/actions/workflows/{name}/runs?branch=main&per_page=10"],repo)
    for r in result["workflow_runs"]:
        if r["status"] in ACTIVE:
            return True
        created = datetime.fromisoformat(r["created_at"].replace("Z","+00:00"))
        if now-created < timedelta(minutes=12):
            return True
    return False

def plan(root, now, previous, mycar_receipt=(None,False), direct=False, cross=False, web_proofs=None):
    current = window(now)
    if not current:
        return None
    day, slot, elapsed = current
    attempts = dict(previous.get("attempts", {}))
    last_attempts = dict(previous.get("lastAttempts", {}))
    result = {"date":day,"slot":slot,"observedAt":now.isoformat(),"attempts":attempts,
              "brands":{},"actions":[],"recoveryRequests":[],"sourceCount":0,"sourcesWithCandidates":0,
              "lastAttempts":last_attempts,"retryCooldown":{}}
    candidates = read(root/"editions"/"research"/f"{day}-{slot}-candidates.json")
    if isinstance(candidates, dict):
        result["sourceCount"] = candidates.get("sourcesAttempted",0)
        result["sourcesWithCandidates"] = candidates.get("sourcesWithCurrentCandidates",0)
    def request(stage):
        if stage in result["actions"]:
            return
        if attempts.get(stage,0) >= LIMITS[stage]:
            try:
                last = datetime.fromisoformat(last_attempts.get(stage, ""))
                cooled = now - last >= timedelta(hours=1)
            except (ValueError, TypeError):
                cooled = False
                last_attempts[stage] = now.isoformat()
            if not cooled:
                result["retryCooldown"][stage] = "RECHECK_AFTER_60_MINUTES"
                return
            attempts[stage] = 0
        result["actions"].append(stage)
    if not candidates:
        request("discovery")
    for brand,n in BRANDS.items():
        b = {"newsCount":n, "editorial":"WAITING_REVIEW", "media":"PENDING", "web":"UNCONFIRMED",
             "instagram":"NOT_SENT", "facebook":"UNCONFIRMED", "tiktok":"UNCONFIRMED"}
        result["brands"][brand] = b
        # Failure in one brand must not prevent inspecting the other.
        try:
            m = inspect_media(root,brand,day,slot)
            receipt, known = (local_orbiuno_receipt(root,day,slot),True) if brand=="orbiuno" else mycar_receipt
            state = receipt_state(receipt, m["sha256"] if m else None, known)
            b["instagram"] = state
            if m:
                b.update(media="APPROVED",editorial="PRODUCED",sha256=m["sha256"])
                proof=(web_proofs or {}).get(brand)
                if proof_matches(brand, proof, m, day, slot):
                    b.update(web="VERIFIED",webProof=proof)
                if state in {"PUBLISHED","PUBLISHED_LINK_PENDING"}:
                    b["instagramId"]=str(receipt["id"])
                    b["instagramUrl"]=receipt.get("permalink") or receipt.get("url")
                if (brand == "orbiuno" and direct and elapsed >= 120 and b["web"] == "VERIFIED"
                        and state in {"RECONCILE", "PUBLISHED_LINK_PENDING"}):
                    request("reconcile-orbiuno")
                if state=="NOT_SENT" and brand=="orbiuno" and b["web"]=="VERIFIED":
                    if direct and elapsed >= 120:
                        request("instagram-orbiuno")
                    elif direct:
                        b["instagram"]="WAITING_PUBLICATION_HOUR"
                    else:
                        b["instagram"]="AUTHORIZED_FALLBACK_REQUIRED"
                if state=="NOT_SENT" and elapsed >= 120 and brand=="mycar" and b["web"]=="VERIFIED":
                    if cross: request("instagram-mycar")
                if brand=="orbiuno" and b["web"]!="VERIFIED" and state=="NOT_SENT":
                    request("verify")
            elif state in {"RECONCILE","PUBLISHED","PUBLISHED_LINK_PENDING"}:
                b["editorial"]="LOCKED_BY_RECEIPT"
            else:
                doc=read(root/"editions"/"research"/f"{brand}-{day}-{slot}-ready.json")
                pool=reviewed_pool(doc,brand,day,slot,history(root,brand,day,slot))
                b["reviewedCandidates"]=len(pool)
                if len(pool)>=n:
                    b["editorial"]="READY" if len(pool)>=n+3 else "READY_RESERVES_LOW"
                    if elapsed>=60: request("production")
                elif elapsed>=30:
                    b["editorial"]="REVIEW_REQUIRED_OR_RESERVES_EXHAUSTED"
            if state=="RECEIPT_UNAVAILABLE" and brand=="mycar":
                b["instagram"]="EXTERNAL_SCHEDULE_UNVERIFIED"
        except (ValueError, OSError, KeyError, TypeError, AttributeError):
            b["editorial"]="INPUT_INVALID"
    # Actionable durable handoff for the authorized editorial/connector task.
    # GitHub cannot execute that task itself; never pretend a request is completion.
    for brand, b in result["brands"].items():
        key=f"{brand}-{day}-{slot}"
        review=b["editorial"] in {"WAITING_REVIEW","REVIEW_REQUIRED_OR_RESERVES_EXHAUSTED","INPUT_INVALID"}
        if review and elapsed>=30:
            result["recoveryRequests"].append({
                "brand":brand,"stage":"EDITORIAL_REVIEW","state":"OPEN",
                "candidatePath":f"editions/research/{day}-{slot}-candidates.json",
                "outputPath":f"editions/research/{key}-ready.json",
                "minimumReviewed":BRANDS[brand],"reserveTarget":3,
                "instruction":"Review original articles and licensed photographs; skip rejected candidates, use other sources; never auto-approve RSS."
            })
        if b["instagram"] == "PUBLISHED_LINK_PENDING":
            result["recoveryRequests"].append({
                "brand":brand,"stage":"INSTAGRAM_PERMALINK_LOOKUP","state":"OPEN",
                "reason":b["instagram"],"instagramId":b["instagramId"],
                "instruction":"Use the authorized read-only lookup for this Instagram ID. Verify account and edition, then save the official permalink in the existing receipt. Never send another POST."
            })
        if b["instagram"] in {"AUTHORIZED_FALLBACK_REQUIRED","RECONCILE","EXTERNAL_SCHEDULE_UNVERIFIED"} and (brand=="orbiuno" or elapsed>=120) and not review:
            result["recoveryRequests"].append({
                "brand":brand,"stage":"PUBLICATION_RECONCILIATION","state":"OPEN",
                "reason":b["instagram"],
                "instruction":"Check actual account, receipts, web QA and exclusive reservation; use only authorized publisher; never retry uncertain POST."
            })
        b["instagramClosed"] = b["instagram"] == "PUBLISHED"
    result["instagramClosed"] = all(b["instagramClosed"] for b in result["brands"].values())
    return result

def promote_review(root, brand, day, slot):
    """Only accept a complete, editor-reviewed handoff with its approved binary assets."""
    folder = root / "editions" / "research"
    key = f"{brand}-{day}-{slot}"
    ready = folder / f"{key}-ready.json"
    reviewed = folder / f"{key}-reviewed.json"
    if ready.exists() or not reviewed.is_file():
        return None
    doc = read(reviewed)
    items = reviewed_pool(doc, brand, day, slot, history(root, brand, day, slot))
    reserve_count = len(doc.get("reserveNews", []))
    if reserve_count < 3 or len(items) != BRANDS[brand] + reserve_count:
        raise ValueError("REVIEWED_POOL_INCOMPLETE_OR_DUPLICATE")
    for item in items:
        if (item.get("photoRightsVerified") is not True or item.get("logoVerified") is not True
                or not all(item.get(k) for k in ("publishedAt", "photoAuthor", "photoLicense",
                                                 "photoSource", "photoOriginalUrl"))):
            raise ValueError("REVIEW_EVIDENCE_INCOMPLETE")
        for kind, suffix in (("photo", ".jpg"), ("logo", ".png")):
            digest = (item.get("assetSha256") or {}).get(kind, "")
            if not re.fullmatch(r"[a-f0-9]{64}", digest):
                raise ValueError("ASSET_DIGEST_MISSING")
            asset = root / "editorial" / "approved-assets" / (digest + suffix)
            if not asset.is_file() or hashlib.sha256(asset.read_bytes()).hexdigest() != digest:
                raise ValueError("APPROVED_ASSET_UNAVAILABLE")
    # Link a complete temporary copy so concurrent writers cannot replace an existing ready.
    with tempfile.NamedTemporaryFile(dir=folder, mode="w", encoding="utf-8") as temp:
        json.dump(doc, temp, ensure_ascii=False, indent=2)
        temp.write("\n")
        temp.flush()
        try:
            os.link(temp.name, ready)
        except FileExistsError:
            return None
    return ready.relative_to(root).as_posix()


def prepare(root, now):
    current=window(now)
    if not current: return None
    day,slot,elapsed=current
    path=root/"editions"/"orchestrator"/f"{day}-{slot}.json"
    previous=read(path) or {}
    proofs={}
    web_errors={}
    if elapsed>=90:
        for brand in BRANDS:
            try:
                m=inspect_media(root,brand,day,slot)
                if not m: continue
                old=previous.get("brands",{}).get(brand,{}).get("webProof")
                if proof_matches(brand, old, m, day, slot):
                    proofs[brand]=old
                else:
                    proofs[brand]=verify_web(root,brand,day,slot,m)
            except (ValueError,OSError,KeyError,TypeError,RuntimeError,subprocess.SubprocessError) as exc:
                web_errors[brand]=type(exc).__name__ + ": " + str(exc)[:180]
                print("WEB_UNCONFIRMED",brand,web_errors[brand],flush=True)
    private_receipt = remote_mycar_receipt(day, slot)
    promotions = {}
    if elapsed >= 30:
        for brand in BRANDS:
            try:
                receipt = private_receipt[0] if brand == "mycar" else local_orbiuno_receipt(root, day, slot)
                media_dir = root / "media" / day / f"edicion-{slot}-{brand}"
                if receipt is not None or (media_dir / "qa.json").exists() or (media_dir / f"{brand}_manifest.json").exists():
                    continue
                promoted = promote_review(root, brand, day, slot)
                if promoted:
                    promotions[brand] = {"readyPath": promoted}
            except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
                promotions[brand] = {"error": str(exc)[:200]}
    report=plan(root,now,previous,private_receipt,
                direct=os.getenv("ORBIUNO_DIRECT_READY")=="true",cross=bool(os.getenv("MYCAR_ORCHESTRATOR_TOKEN")),web_proofs=proofs)
    for brand, reason in web_errors.items():
        report["brands"][brand]["webError"] = reason
    if promotions:
        report["reviewPromotion"] = promotions
    proposed=report["actions"]
    report["actions"]=[]
    report["deferred"]={}
    for stage in proposed:
        try:
            if active_or_recent(stage,now):
                report["deferred"][stage]="ACTIVE_OR_RECENT"
                continue
        except (RuntimeError, ValueError, KeyError, subprocess.SubprocessError):
            report["deferred"][stage]="WORKFLOW_STATUS_UNAVAILABLE"
            continue
        report["actions"].append(stage)
        report["attempts"][stage]=report["attempts"].get(stage,0)+1
        report["lastAttempts"][stage]=now.isoformat()
    save(path,report)
    print(json.dumps(report,ensure_ascii=False))
    return path

def dispatch(path, now):
    report=read(path)
    current=window(now)
    if not current or (report["date"],report["slot"])!=current[:2]:
        raise RuntimeError("STALE_PLAN")
    observed=datetime.fromisoformat(report["observedAt"])
    if not timedelta(0)<=now-observed<=timedelta(minutes=10):
        raise RuntimeError("STALE_PLAN")
    for stage in report["actions"]:
        repo,name=WORKFLOWS[stage]
        try:
            if stage in {"instagram-mycar","instagram-orbiuno","reconcile-orbiuno"} and current[2]<120:
                raise RuntimeError("BEFORE_PUBLICATION")
            if active_or_recent(stage,now):
                print("SKIP_ACTIVE",stage)
                continue
            args=["workflow","run",name,"--repo",repo,"--ref","main"]
            if stage in {"instagram-orbiuno", "reconcile-orbiuno"}:
                args += ["-f", "slot=" + report["slot"]]
            if stage == "reconcile-orbiuno":
                args += ["-f", "reconcile_only=true"]
            gh(args,repo,False)
            print("WORKFLOW_REQUESTED",stage,flush=True)
        except (RuntimeError, ValueError, KeyError, subprocess.SubprocessError) as exc:
            # Dispatch failure is NOT a social send failure; leave existing ledger intact.
            print("DISPATCH_UNCONFIRMED",stage,type(exc).__name__,flush=True)

class Tests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.root=Path(self.tmp.name)
        self.day="2026-11-29"
    def tearDown(self): self.tmp.cleanup()
    def at(self,h,m=0):
        return datetime(2026,11,29,h,m,tzinfo=BOGOTA)
    def story(self,i):
        url=f"https://example.org/story/{i}"
        return dict(url=url,title=f"Noticia {i}",source="Example",originalArticleReviewed=True,
                    originalArticleTextEs="texto "*120,originalArticleSourceUrls=[url],
                    photoMatchReviewed=True,photoCommonsTitle="File:Example.jpg",photoCaption="Archivo")
    def doc(self,b):
        n=BRANDS[b]
        return dict(brand=b.upper(),editionDate=self.day,editionSlot="08:00",sourceOnly=False,editorialApproved=True,
                    news=[self.story(i) for i in range(n)],reserveNews=[self.story(i) for i in range(n,n+3)])
    def media(self,b):
        n=BRANDS[b]; p=self.root/"media"/self.day/f"edicion-0800-{b}";p.mkdir(parents=True)
        name=f"{b.upper()}_{self.day}_0800_{n}_NOTICIAS.mp4";(p/name).write_bytes(b"fixture")
        sha=hashlib.sha256(b"fixture").hexdigest()
        save(p/f"{b}_manifest.json",dict(brand=b,edition=self.day,slot="08:00",video=name,sha256=sha,
             newsCount=n,imagesCount=n,logosCount=n,fullNewsAudioFiles=n,voice="es-CO-SalomeNeural",voiceSpeed=1.25,
             sourceUrls=[self.story(i)["url"] for i in range(n)],photoCredits=[dict(rightsVerified=True,author="a",license="CC0",source="s")]*n))
        save(p/"qa.json",dict(readyForWebSync=True,brands={b:dict(sha256=sha)}))
        return sha
    def test_discovery_review_replenishment_and_production(self):
        folder=self.root/"editions/research"
        save(folder/f"{self.day}-0800-candidates.json",{"sourcesAttempted":95,"sourcesWithCurrentCandidates":24})
        report=plan(self.root,self.at(6,30),{})
        self.assertEqual(report["brands"]["mycar"]["editorial"],"REVIEW_REQUIRED_OR_RESERVES_EXHAUSTED")
        pack=self.doc("mycar")
        for item in pack["news"][:3]:
            item["photoMatchReviewed"]=False
        pack["reserveNews"]=[]
        path=folder/f"mycar-{self.day}-0800-ready.json"
        save(path,pack)
        self.assertNotIn("production",plan(self.root,self.at(7),{})["actions"])
        pack["reserveNews"]=[self.story(i) for i in range(5,11)]
        save(path,pack)
        self.assertNotIn("production",plan(self.root,self.at(6,59),{})["actions"])
        recovered=plan(self.root,self.at(7),{})
        self.assertEqual(recovered["brands"]["mycar"]["editorial"],"READY")
        self.assertIn("production",recovered["actions"])

    def test_review_handoff_checks_hashes_and_preserves_existing_ready(self):
        brand = "mycar"
        key = f"{brand}-{self.day}-0800"
        folder = self.root / "editions" / "research"
        approved = self.root / "editorial" / "approved-assets"
        approved.mkdir(parents=True)
        doc = self.doc(brand)
        hashes = {}
        for kind, suffix in (("photo", ".jpg"), ("logo", ".png")):
            content = kind.encode()
            digest = hashlib.sha256(content).hexdigest()
            hashes[kind] = digest
            (approved / (digest + suffix)).write_bytes(content)
        for item in doc["news"] + doc["reserveNews"]:
            item.update(assetSha256=hashes, publishedAt=self.day, photoAuthor="author",
                        photoLicense="CC0", photoSource="source", photoOriginalUrl="original",
                        photoRightsVerified=True, logoVerified=True)
        reviewed = folder / (key + "-reviewed.json")
        ready = folder / (key + "-ready.json")
        save(reviewed, doc)
        cached = approved / (hashes["photo"] + ".jpg")
        cached.write_bytes(b"wrong")
        with self.assertRaisesRegex(ValueError, "APPROVED_ASSET"):
            promote_review(self.root, brand, self.day, "0800")
        self.assertFalse(ready.exists())
        cached.write_bytes(b"photo")
        self.assertTrue(promote_review(self.root, brand, self.day, "0800"))
        self.assertEqual(read(ready), doc)
        save(reviewed, {"replacement": True})
        self.assertIsNone(promote_review(self.root, brand, self.day, "0800"))
        self.assertEqual(read(ready), doc)

    def test_mycar_requires_reader_portal_and_current_feed(self):
        manifest = {"sha256": "a" * 64}
        proof = {"sha256": manifest["sha256"], "resources": 17}
        self.assertFalse(proof_matches("mycar", proof, manifest, self.day, "0800"))
        proof.update(readerPortal="https://busco-autos.pages.dev/noticias/", feedEditionId=f"MYCAR-{self.day}-1800")
        self.assertFalse(proof_matches("mycar", proof, manifest, self.day, "0800"))
        proof["feedEditionId"] = f"MYCAR-{self.day}-0800"
        self.assertTrue(proof_matches("mycar", proof, manifest, self.day, "0800"))

    def test_schedule(self):
        self.assertIsNone(window(self.at(5,59)))
        self.assertEqual(window(self.at(6)),(self.day,"0800",0))
        self.assertEqual(window(self.at(15,59)),(self.day,"0800",599))
        self.assertEqual(window(self.at(16)),(self.day,"1800",0))
        self.assertEqual(window(self.at(18))[2],120)
    def test_reserve_dedupe(self):
        d=self.doc("orbiuno"); d["news"][0]["photoMatchReviewed"]=False
        pool=reviewed_pool(d,"orbiuno",self.day,"0800",[self.story(1)["url"]+"?utm_x=1"])
        self.assertEqual(len(pool),7)
        self.assertNotIn(self.story(0)["url"],[x["url"] for x in pool])
    def test_source_only_blocks(self):
        d=self.doc("mycar");d["sourceOnly"]=True
        self.assertEqual(reviewed_pool(d,"mycar",self.day,"0800"),[])
    def test_before_hour(self):
        sha=self.media("orbiuno")
        r=plan(self.root,self.at(7,45),{},direct=True)
        self.assertNotIn("instagram-orbiuno",r["actions"])
        self.assertIn("verify",r["actions"])
        proofs={"orbiuno":{"sha256":sha,"resources":20}}
        self.assertNotIn("instagram-orbiuno",plan(self.root,self.at(6,15),{},direct=True,web_proofs=proofs)["actions"])
    def test_publish_gate_and_cap(self):
        sha=self.media("orbiuno")
        proofs={"orbiuno":{"sha256":sha,"resources":20}}
        self.assertNotIn("instagram-orbiuno",plan(self.root,self.at(8),{},direct=True)["actions"])
        self.assertIn("instagram-orbiuno",plan(self.root,self.at(8),{},direct=True,web_proofs=proofs)["actions"])
        self.assertNotIn("instagram-orbiuno",plan(self.root,self.at(8),{"attempts":{"instagram-orbiuno":3}},direct=True,web_proofs=proofs)["actions"])
    def test_cooldown_reopens_safe_stage_only(self):
        sha=self.media("orbiuno")
        proofs={"orbiuno":{"sha256":sha,"resources":20}}
        old={"attempts":{"instagram-orbiuno":3},"lastAttempts":{"instagram-orbiuno":self.at(8).isoformat()}}
        self.assertNotIn("instagram-orbiuno",plan(self.root,self.at(8,59),old,direct=True,web_proofs=proofs)["actions"])
        self.assertIn("instagram-orbiuno",plan(self.root,self.at(9),old,direct=True,web_proofs=proofs)["actions"])
        save(self.root/"editions/publication-ledger"/f"{self.day}-0800.json",{"orbiuno":{"state":"publishing"}})
        self.assertNotIn("instagram-orbiuno",plan(self.root,self.at(9),old,direct=True,web_proofs=proofs)["actions"])
    def test_published_missing_link_no_retry(self):
        sha=self.media("orbiuno")
        save(self.root/"editions/publication-ledger"/f"{self.day}-0800.json",{"orbiuno":{"state":"published","id":"123","sha256":sha}})
        r=plan(self.root,self.at(8),{},direct=True)
        self.assertEqual(r["brands"]["orbiuno"]["instagram"],"PUBLISHED_LINK_PENDING")
        self.assertNotIn("instagram-orbiuno",r["actions"])
        self.assertFalse(r["brands"]["orbiuno"]["instagramClosed"])
        self.assertFalse(r["instagramClosed"])
        self.assertTrue(any(q["stage"]=="INSTAGRAM_PERMALINK_LOOKUP" and q["instagramId"]=="123"
                            for q in r["recoveryRequests"]))
    def test_instagram_close_requires_both_receipts_with_links(self):
        sha_o, sha_m = self.media("orbiuno"), self.media("mycar")
        o_path = self.root/"editions/publication-ledger"/f"{self.day}-0800.json"
        o = {"state":"published","id":"123","sha256":sha_o,"permalink":"https://www.instagram.com/reel/abc/"}
        m = {"state":"published","id":"456","sha256":sha_m}
        save(o_path,{"orbiuno":o})
        r=plan(self.root,self.at(8),{},mycar_receipt=(m,True))
        self.assertTrue(r["brands"]["orbiuno"]["instagramClosed"])
        self.assertFalse(r["instagramClosed"])
        self.assertFalse(any(a.startswith("instagram-") for a in r["actions"]))
        m["permalink"]="https://www.instagram.com/reel/def/"
        r=plan(self.root,self.at(8),r,mycar_receipt=(m,True))
        self.assertTrue(r["instagramClosed"])
        self.assertFalse(any(q["stage"]=="INSTAGRAM_PERMALINK_LOOKUP" for q in r["recoveryRequests"]))
    def test_orbiuno_pending_link_requests_read_only_reconciliation(self):
        sha = self.media("orbiuno")
        save(self.root/"editions/publication-ledger"/f"{self.day}-0800.json",
             {"orbiuno": {"state": "published_link_pending", "id": "123", "sha256": sha}})
        proof = {"sha256": sha, "resources": 20, "url": f"https://colombia-al-dia.pages.dev/orbiuno-{self.day}-0800.html",
                 "verifiedAt": self.at(8).isoformat()}
        r = plan(self.root, self.at(8), {}, direct=True, web_proofs={"orbiuno": proof})
        self.assertEqual(r["brands"]["orbiuno"]["instagram"], "PUBLISHED_LINK_PENDING")
        self.assertIn("reconcile-orbiuno", r["actions"])
        self.assertNotIn("instagram-orbiuno", r["actions"])

    def test_uncertain_no_retry(self):
        self.media("orbiuno")
        save(self.root/"editions/publication-ledger"/f"{self.day}-0800.json",{"orbiuno":{"state":"publishing"}})
        self.assertNotIn("instagram-orbiuno",plan(self.root,self.at(8),{},direct=True,web_proofs={"orbiuno":{"sha256":inspect_media(self.root,"orbiuno",self.day,"0800")["sha256"],"resources":20}})["actions"])
    def test_brand_independent_and_no_unapproved_promotion(self):
        save(self.root/"editions/research"/f"mycar-{self.day}-0800-ready.json",self.doc("mycar"))
        r=plan(self.root,self.at(7),{})
        self.assertIn("production",r["actions"])
        self.assertEqual(r["brands"]["orbiuno"]["editorial"],"REVIEW_REQUIRED_OR_RESERVES_EXHAUSTED")
    def test_cross_repo_unknown_never_dispatch(self):
        self.media("mycar")
        self.assertNotIn("instagram-mycar",plan(self.root,self.at(8),{},cross=True)["actions"])
    def test_no_credentials_no_send(self):
        sha=self.media("orbiuno")
        r=plan(self.root,self.at(8),{},web_proofs={"orbiuno":{"sha256":sha,"resources":20}})
        self.assertEqual(r["brands"]["orbiuno"]["instagram"],"AUTHORIZED_FALLBACK_REQUIRED")
        self.assertNotIn("instagram-orbiuno",r["actions"])
    def test_review_handoff_is_actionable_and_independent(self):
        save(self.root/"editions/research"/f"mycar-{self.day}-0800-ready.json",self.doc("mycar"))
        r=plan(self.root,self.at(8),{})
        requests=[x for x in r["recoveryRequests"] if x["stage"]=="EDITORIAL_REVIEW"]
        self.assertEqual([x["brand"] for x in requests],["orbiuno"])
        self.assertEqual(requests[0]["outputPath"],f"editions/research/orbiuno-{self.day}-0800-ready.json")
        self.assertIn("production",r["actions"])
    def test_fallback_handoff_does_not_send(self):
        sha=self.media("orbiuno")
        r=plan(self.root,self.at(8),{},web_proofs={"orbiuno":{"sha256":sha,"resources":20}})
        self.assertTrue(any(x["brand"]=="orbiuno" and x["stage"]=="PUBLICATION_RECONCILIATION" for x in r["recoveryRequests"]))
        self.assertNotIn("instagram-orbiuno",r["actions"])
    def test_bad_sha_blocks(self):
        self.media("orbiuno")
        (self.root/"media"/self.day/"edicion-0800-orbiuno"/f"ORBIUNO_{self.day}_0800_6_NOTICIAS.mp4").write_bytes(b"bad")
        self.assertIsNone(inspect_media(self.root,"orbiuno",self.day,"0800"))

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--test",action="store_true")
    p.add_argument("--prepare",action="store_true")
    p.add_argument("--dispatch",type=Path)
    args=p.parse_args()
    if args.test:
        suite=unittest.defaultTestLoader.loadTestsFromTestCase(Tests)
        raise SystemExit(0 if unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful() else 1)
    if args.prepare:
        prepare(ROOT,now_local())
    elif args.dispatch:
        dispatch(args.dispatch,now_local())
    else:
        p.error("Specify --test, --prepare or --dispatch")

if __name__=="__main__":
    main()
