#!/usr/bin/env python3
"""Produce approved daily editions using the last working renderer."""
from __future__ import annotations
import io
import json
import hashlib
import html
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from PIL import Image, ImageOps, ImageDraw, ImageFont, ImageFilter
import requests

ROOT=Path(__file__).resolve().parents[2]
from datetime import datetime, date
from zoneinfo import ZoneInfo
DAY=os.environ.get("EDITION_DAY", datetime.now(ZoneInfo("America/Bogota")).date().isoformat())
SLOT=os.environ.get("EDITION_SLOT", "08:00")
assert date.fromisoformat(DAY).isoformat()==DAY and SLOT in ("08:00","18:00")
STAMP=SLOT.replace(":","")
LABEL=date.fromisoformat(DAY).strftime("%d/%m/%Y")+" · "+("08:00 a. m." if SLOT=="08:00" else "06:00 p. m.")+" · Colombia"
BRAND=os.environ["NEWS_BRAND"]
assert BRAND in ("orbiuno","mycar")
WORK=ROOT/"build"/f"edicion-{DAY}-{STAMP}"/BRAND
OUT=ROOT/"media"/DAY/(f"edicion-{STAMP}-"+BRAND)
RESEARCH=ROOT/"editions"/"research"/(f"{BRAND}-{DAY}-{STAMP}-ready.json")
BASE_FONT="/usr/share/fonts/truetype/dejavu/DejaVuSans"
LINKS={"orbiuno":"https://colombia-al-dia.pages.dev/","mycar":"https://busco-autos.pages.dev/"}
HANDLES={"orbiuno":"@resumen.noticias","mycar":"@mycar.buscoautos"}


def run(*args):
    result=subprocess.run([str(a) for a in args],capture_output=True,text=True,timeout=600)
    if result.returncode:
        print(result.stdout[-3000:],flush=True)
        print(result.stderr[-3000:],file=sys.stderr,flush=True)
        result.check_returncode()
    return result

def font(sz,bold=True):
    return ImageFont.truetype(BASE_FONT+("-Bold" if bold else "")+".ttf",sz)

def lines(d,content,sz,maxwidth,maxlines=3):
    f=font(sz);res=[];line=""
    for word in content.split():
        proposed=(line+" "+word).strip()
        if line and d.textbbox((0,0),proposed,font=f)[2]>maxwidth:
            res.append(line);line=word
        else:line=proposed
    if line:res.append(line)
    if len(res)>maxlines:raise ValueError("Titular no cabe: "+content)
    return res

def reuse_approved_asset(story, kind, output):
    digest = (story.get("assetSha256") or {}).get(kind, "")
    if not re.fullmatch(r"[a-f0-9]{64}", digest):
        return False
    cached = ROOT / "editorial" / "approved-assets" / (digest + output.suffix)
    if not cached.is_file():
        return False
    data = cached.read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("La huella del recurso guardado no coincide")
    with Image.open(io.BytesIO(data)) as asset:
        if asset.format != ("JPEG" if kind == "photo" else "PNG"):
            raise ValueError("Tipo de recurso guardado inesperado")
        asset.verify()
    output.write_bytes(data)
    return True


def photo_and_credit(brand,idx,directory,story):
    from urllib.parse import urlsplit
    from scripts.orbiuno_media_assets import decode_image
    name = f"foto-{idx+1:02d}.jpg"
    if (story.get("photoRightsVerified") is True and story.get("photoMatchReviewed") is True
            and all(story.get(k) for k in ("photoAuthor","photoLicense","photoSource","photoCommonsTitle","photoOriginalUrl"))
            and reuse_approved_asset(story, "photo", directory / name)):
        return {"file": name, "title": story["photoCommonsTitle"].removeprefix("File:"),
                "source": story["photoSource"], "license": story["photoLicense"],
                "author": story["photoAuthor"], "context": story["photoCaption"],
                "rightsVerified": True, "imageType": "archival_relevant_photo",
                "originalUrl": story["photoOriginalUrl"], "modified": True}
    alt=story.get("alternatePhoto")
    if alt:
        if alt.get("license")!="Unsplash License" or urlsplit(alt["page"]).hostname!="unsplash.com" or urlsplit(alt["url"]).hostname!="images.unsplash.com":
            raise ValueError("Proveedor o licencia alternativa inválidos")
        if not all(alt.get(k) for k in ("title","author","context")):
            raise ValueError("Faltan créditos")
        with requests.get(alt["url"],timeout=(10,35),stream=True,allow_redirects=False) as r:
            r.raise_for_status()
            if r.status_code!=200 or not r.headers.get("Content-Type","").startswith("image/"):
                raise RuntimeError("Foto alternativa no disponible")
            raw=bytearray()
            for chunk in r.iter_content(65536):
                raw.extend(chunk)
                if len(raw)>12000000:
                    raise ValueError("Foto demasiado grande")
        im=decode_image(bytes(raw))
        name=f"foto-{idx+1:02d}.jpg"
        im.save(directory/name,quality=87,optimize=True)
        return {"file":name,"title":alt["title"],"source":alt["page"],"license":alt["license"],"author":alt["author"],
                "context":alt["context"],"rightsVerified":True,"imageType":"archival_relevant_photo","originalUrl":alt["url"],"modified":True}

    from scripts.orbiuno_media_assets import commons_info,fetch,decode_image
    title,context=(story.get("photoCommonsTitle") or "").removeprefix("File:"),story["photoCaption"]
    meta=commons_info("File:"+title)
    assert meta.get("author") and meta.get("license") and meta.get("page")
    assert ("creativecommons" not in meta["license"].lower())
    raw=fetch(meta["url"])
    im=decode_image(raw)
    name=f"foto-{idx+1:02d}.jpg"
    im.save(directory/name,quality=87,optimize=True)
    credit={"file":name,"title":title,"source":meta["page"],"license":meta["license"],
            "author":meta["author"],"context":context,"rightsVerified":True,
            "imageType":"archival_relevant_photo","originalUrl":meta.get("original_url",""),
            "modified":True}
    return credit

def source_logo(url,directory,idx):
    from urllib.parse import urlsplit
    h=urlsplit(url).hostname
    if not h or not re.fullmatch(r"[a-z0-9.-]+",h):raise ValueError("Fuente sin dominio")
    # Identidad verificada en la cabecera oficial de APA News en español.
    official={
        "es.apanews.net": (
            "https://b3017194.assetcdn.net/2.0/3017194/wp-content/uploads/sites/10/2026/08/LOGO-APA-SPANISH.png?lossy=1&strip=1&webp=1",
            "https://fr.apanews.net/wp-content/uploads/sites/2/2026/07/maincolor-apanews-2.png",
        ),
    }
    candidates=[("https://www.google.com/s2/favicons",{"domain":h,"sz":"256"})]
    candidates.extend((asset,None) for asset in official.get(h,()))
    for endpoint,params in candidates:
        try:
            with requests.get(endpoint,params=params,timeout=(8,20),stream=True,
                              allow_redirects=params is not None,
                              headers={"User-Agent":"ORBIUNO-media/1.0"}) as res:
                if res.status_code!=200 or not res.headers.get("Content-Type","").lower().startswith("image/"):
                    continue
                raw=bytearray()
                for chunk in res.iter_content(65536):
                    raw.extend(chunk)
                    if len(raw)>2_000_000:
                        raise ValueError("Logo demasiado grande")
            if len(raw)<200:continue
            with Image.open(io.BytesIO(raw)) as f:
                if min(f.size)<16 or f.width*f.height>12_000_000:continue
                f.load()
                icon=f.convert("RGBA")
                if icon.getbbox() is None:continue
                if min(icon.size)<96:
                    icon=ImageOps.contain(icon,(128,128),method=Image.Resampling.NEAREST)
                elif max(icon.size)>512:
                    icon=ImageOps.contain(icon,(512,512),method=Image.Resampling.LANCZOS)
                name=f"fuente-{idx+1:02d}.png"
                icon.save(directory/name)
                print("SOURCE_LOGO_OK",h,"favicon" if params is not None else "official",flush=True)
                return name
        except (requests.RequestException,OSError,ValueError,Image.DecompressionBombError) as exc:
            print("SOURCE_LOGO_CANDIDATE_FAILED",h,type(exc).__name__,flush=True)
    print("SOURCE_LOGO_UNAVAILABLE",h,flush=True)
    return None

def closing_lines(brand):
    if brand == "mycar":
        return ["BUSCA O VENDE TU CARRO","PUBLICA GRATIS","EN BUSCO AUTOS",HANDLES[brand],LINKS[brand].removeprefix("https://")]
    return ["CONSULTA LAS NOTICIAS","COMPLETAS","EN EL ENLACE DEL PERFIL",HANDLES[brand],LINKS[brand].removeprefix("https://")]

def closing_speech(brand):
    if brand == "mycar":
        return "Busca, publica o vende tu carro gratis en Busco Autos, en el enlace de nuestro perfil."
    return "Consulta las noticias completas en el enlace de nuestro perfil."

def frame(brand,n,credit,logo,number,mode,path,day=DAY,slot=SLOT):
    W,H=1080,1920
    with Image.open(path.parent / credit["file"]) as cover:
        photo = ImageOps.exif_transpose(cover).convert("RGB")
    img = ImageOps.fit(photo, (W, H), method=Image.Resampling.LANCZOS)
    if mode != "outro" and photo.width > photo.height:
        # Preserve the entire scene between the date and the source credit.
        img = img.filter(ImageFilter.GaussianBlur(32))
        top, bottom = 475, 1292
        inset = ImageOps.contain(photo, (W, bottom - top), method=Image.Resampling.LANCZOS)
        img.paste(inset, ((W - inset.width) // 2, (top + bottom - inset.height) // 2))
    d=ImageDraw.Draw(img,"RGBA")
    accent="#51E0D4" if brand=="orbiuno" else "#FFD65B"
    d.rectangle((0,0,W,145),fill=(5,22,45,246))
    d.rectangle((0,0,W,12),fill=accent)
    d.text((52,37),"ORBIUNO" if brand=="orbiuno" else "MYCAR",font=font(60),fill="white")
    d.rounded_rectangle((54,380,905,474),radius=20,fill=(6,20,40,242))
    d.text((74,401),LABEL,font=font(37),fill="#FFDD85")
    if mode=="outro":
        d.rounded_rectangle((60,610,1030,1370),radius=25,fill=(5,22,45,242))
        segments=closing_lines(brand)
        for i,t in enumerate(segments):
            for sz in (48,45,42,39,34,30):
                try:
                    ll=lines(d,t,sz,900,2);break
                except ValueError:continue
            for j,l in enumerate(ll):
                d.text((88,700+i*126+j*(sz+5)),l,font=font(sz),fill=accent if i in (0,2) else "white")
        img.save(path,quality=90);return
    context = str(credit.get("context") or "").strip()
    if "archivo" in context.casefold():
        try:
            caption = lines(d, "Foto de archivo · " + context.removeprefix("Archivo. "), 32, 865, 4)
        except ValueError:
            caption = ["Foto de archivo"]
        d.rounded_rectangle((54, 158, 980, 178 + len(caption) * 42), radius=18, fill=(5,22,45,244))
        for row, label in enumerate(caption):
            d.text((73, 165 + row * 42), label, font=font(32), fill="white")
    # Logo grande fuera de controles inferiores de IG
    d.rounded_rectangle((54,1292,925,1440),radius=20,fill=(5,22,45,244))
    if logo:
        with Image.open(path.parent/logo) as lo:
            stamp=ImageOps.contain(lo.convert("RGBA"),(118,118))
            tile=Image.new("RGBA",(132,132),"white")
            tile.alpha_composite(stamp,((132-stamp.width)//2,(132-stamp.height)//2))
            img.paste(tile.convert("RGB"),(61,1300))
    d=ImageDraw.Draw(img,"RGBA")
    src=n["source"].upper()
    for sz in (44,40,36,32,28):
        try:
            ss=lines(d,src,sz,680 if logo else 850,2);break
        except ValueError:continue
    for i,t in enumerate(ss):d.text((212 if logo else 75,1320+i*(sz+7)),t,font=font(sz),fill=accent)
    d.rectangle((0,1450,W,1780),fill=(5,22,45,248))
    d.rectangle((0,1450,W,1463),fill=accent)
    kicker="PORTADA · "+("6 NOTICIAS" if brand=="orbiuno" else "5 NOTICIAS") if mode=="cover" else f"NOTICIA {number:02d} DE {6 if brand=='orbiuno' else 5}"
    d.text((60,1468),kicker,font=font(30),fill=accent)
    for size in (58,54,50,46,42,38,34):
        try:
            title_lines=lines(d,n["title"],size,915,3);break
        except ValueError:continue
    else:raise ValueError("Titular imposible")
    for i,l in enumerate(title_lines):d.text((60,1517+i*(size+13)),l,font=font(size),fill="white")
    # Crédito reducido con procedencia exacta en descripción y web
    d.rounded_rectangle((54,1810,935,1875),radius=12,fill=(5,22,45,237))
    d.text((67,1825),"FOTO DE ARCHIVO · "+credit["author"][:35],font=font(18),fill="white")
    img.save(path,quality=91)

def duration(file):
    return float(run("ffprobe","-v","error","-show_entries","format=duration",
        "-of","default=nw=1:nk=1",file).stdout.strip())

def encode_frame(image,audio,out):
    run("ffmpeg","-v","error","-y","-loop","1","-framerate","30","-i",image,
        "-i",audio,"-t",str(duration(audio)+.06),"-map","0:v","-map","1:a",
        "-vf","format=yuv420p","-c:v","libx264","-preset","veryfast","-crf","25",
        "-r","30","-c:a","aac","-b:a","128k","-movflags","+faststart","-shortest",out)

def verify_layout(story):
    # Reject a story that cannot fit the approved slide before choosing it.
    with Image.new("RGB",(1080,1920)) as img:
        d=ImageDraw.Draw(img)
        for text,sizes,width,maxlines in (
            (story["title"],(58,54,50,46,42,38,34),915,3),
            (story["source"].upper(),(44,40,36,32,28),680,2),
        ):
            for size in sizes:
                try:
                    lines(d,text,size,width,maxlines)
                    break
                except ValueError:
                    continue
            else:
                raise ValueError("Texto no cabe en lámina")


class StoryAudioFailure(RuntimeError):
    def __init__(self, urls):
        self.urls = set(urls)
        super().__init__("No se pudo validar el audio de la noticia")


def generate_story_audio(input_path, output, story_ids):
    # Solo se atribuye el fallo a una noticia si la misma tanda produjo otras voces.
    report_path = output / "audio_report.json"
    before = report_path.stat().st_mtime_ns if report_path.exists() else None
    try:
        run(sys.executable, ROOT/"scripts/generate_voice.py", "--input", input_path, "--out", output)
    except subprocess.CalledProcessError:
        if not report_path.exists() or report_path.stat().st_mtime_ns == before:
            raise
        report = json.loads(report_path.read_text())
        errors = report.get("errors", [])
        if (report.get("segments") and errors and all(e.get("id") in story_ids for e in errors)
                and not any(re.search(r"HTTP (?:401|403|429|5\d\d)|Too Many Requests|ffmpeg:|Timeout|quota",
                                      e.get("error",""), re.I) for e in errors)):
            raise StoryAudioFailure(story_ids[e["id"]] for e in errors) from None
        raise


def compile_brand(brand,items,reserves=()):
    n_expected=6 if brand=="orbiuno" else 5
    assert len(items)==n_expected
    folder=WORK/brand
    folder.mkdir(parents=True,exist_ok=True)
    creds=[]; logos=[]; selected=[]; seen=set()
    primary_urls = {item.get('url') for item in items}
    reserves = [r for r in reserves if r.get('url') not in primary_urls]
    rejected = set()
    for i, primary in enumerate(items):
        category = primary.get("category")
        # Prefer the original category, but do not strand an otherwise approved edition.
        # Prefer category coverage; never stop solely because a category has no reserve.
        def compatible(r):
            return not category or category in (r.get("reserveForCategories") or [r.get("category")])
        matching = [r for r in reserves if compatible(r)]
        matching.sort(key=lambda r: len(r.get("reserveForCategories") or [r.get("category")]))
        # Categories are preferences during recovery, not a terminal condition.
        # Keep matching reserves first; any other fully approved item can fill a failed slot.
        alternatives = [r for r in reserves if not compatible(r)]
        for n in [primary, *matching, *alternatives]:
            if not n.get("url") or n["url"] in seen or n["url"] in rejected:
                continue
            try:
                if n.get("originalArticleReviewed") is not True or len(n.get("originalArticleTextEs",""))<640:
                    raise ValueError("Artículo no aprobado")
                if not n["url"].startswith("https://") or n.get("originalArticleSourceUrls")!=[n["url"]]:
                    raise ValueError("Fuente original no aprobada")
                verify_layout(n)
                credit=photo_and_credit(brand,i,folder,n)
                logo = f"fuente-{i+1:02d}.png"
                if not (n.get("logoVerified") is True and reuse_approved_asset(n, "logo", folder / logo)):
                    logo=source_logo(n["url"],folder,i)
                if not logo: raise RuntimeError("Logo de fuente no disponible")
            except (ValueError, OSError, RuntimeError, KeyError, TypeError, AttributeError, AssertionError, requests.RequestException) as exc:
                # Never retry a rejected candidate in this render. On throttling, abandon
                # this candidate and prefer already cached assets or a different provider;
                # the normal supervisor cooldown governs any later render attempt.
                rejected.add(n.get("url"))
                if getattr(getattr(exc,"response",None),"status_code",None)==429 or "429" in str(exc):
                    print("CANDIDATE_RATE_LIMITED", n.get("url"), flush=True)
                print("CANDIDATE_REJECTED", n.get("url"), type(exc).__name__, str(exc)[:120] if isinstance(exc, ValueError) else "", flush=True)
                continue
            n=dict(n,order=i+1);selected.append(n);seen.add(n["url"]);creds.append(credit);logos.append(logo)
            print("MEDIA_CHECK",brand,i+1,credit["license"],credit["author"],flush=True)
            break
        else:
            raise RuntimeError(f"Reservas verificadas insuficientes para {category or brand}")
    if len(selected)!=n_expected: raise RuntimeError("Reservas verificadas insuficientes")
    items=selected
    # Portada visual sin locución. Cierre específico de cada marca.
    outro=closing_speech(brand)
    ids=[f"n{i:02d}" for i in range(1,n_expected+1)]+["despedida"]
    scripts=[(n.get("spoken") or n.get("reelLine") or n["summary"]) for n in items]+[outro]
    voices={"segments":[{"id":sid,"text":text} for sid,text in zip(ids,scripts)]}
    voice_input=folder/"voice_input.json"
    voice_input.write_text(json.dumps(voices,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    audio=folder/"audio"
    generate_story_audio(voice_input, audio, {sid: n["url"] for sid, n in zip(ids, items)})
    report=json.loads((audio/"audio_report.json").read_text())
    assert report["status"]=="ok" and report["voice"]=="es-CO-SalomeNeural"
    assert report["tempo"]==1.25 and len(report["segments"])==n_expected+1
    # Narración WEB COMPLETA: redactado propio íntegro, sin leer resumen.
    full_input=folder/"full_voice_input.json"
    full_input.write_text(json.dumps({"segments":[{"id":f"full{i:02d}",
        "text":n["originalArticleTextEs"]} for i,n in enumerate(items,1)]},
        ensure_ascii=False),encoding="utf-8")
    full_audio=folder/"full_audio"
    generate_story_audio(full_input, full_audio, {f"full{i:02d}": n["url"] for i,n in enumerate(items,1)})
    full_report=json.loads((full_audio/"audio_report.json").read_text())
    assert full_report["status"]=="ok" and full_report["tempo"]==1.25
    assert len(full_report["segments"])==n_expected
    scenes=[(n,credit,lo,"story",i) for i,(n,credit,lo) in enumerate(zip(items,creds,logos),1)]
    scenes.append((items[0],creds[0],logos[0],"outro",n_expected+1))
    segments=[]
    cover_path=folder/"slide-cover.jpg"
    frame(brand,items[0],creds[0],logos[0],1,"cover",cover_path)
    cover_part=folder/"part-cover.mp4"
    # Use the first voice stream for identical audio codec parameters, but mute it.
    # Keep the first news narration intact in its own subsequent segment.
    run("ffmpeg","-v","error","-y","-loop","1","-framerate","30","-i",cover_path,
        "-i",audio/(ids[0]+".mp3"),"-t","1.5","-map","0:v","-map","1:a",
        "-af","volume=0","-vf","format=yuv420p","-c:v","libx264","-preset","veryfast","-crf","25",
        "-r","30","-c:a","aac","-b:a","128k","-movflags","+faststart",cover_part)
    assert 1.4 <= duration(cover_part) <= 1.7
    segments.append(cover_part)
    for i,(n,credit,lo,mode,number) in enumerate(scenes):
        filename=folder/f"slide-{i:02}.jpg"
        frame(brand,n,credit,lo,number,mode,filename)
        ap=audio/(ids[i]+".mp3")
        if not ap.exists():raise ValueError("Audio ausente")
        part=folder/f"part-{i:02}.mp4"
        encode_frame(filename,ap,part)
        segments.append(part)
    playlist=folder/"parts.txt"
    playlist.write_text("".join("file '"+str(x.absolute())+"'\n" for x in segments),encoding="utf-8")
    final=OUT/f"{brand.upper()}_{DAY}_{STAMP}_{n_expected}_NOTICIAS.mp4"
    OUT.mkdir(parents=True,exist_ok=True)
    run("ffmpeg","-v","error","-y","-f","concat","-safe","0","-i",playlist,
        "-c","copy","-movflags","+faststart",final)
    assert final.stat().st_size>200_000
    sec=duration(final)
    assert 15<sec<180
    sha=hashlib.sha256(final.read_bytes()).hexdigest()
    url=LINKS[brand]
    caption=[f"{'ORBIUNO' if brand=='orbiuno' else 'MYCAR'} | {LABEL}",
        f"{n_expected} noticias verificadas con enlaces a las fuentes originales."]
    for i,n in enumerate(items,1):
        caption.append(f"{i}. {n['title']}\n{n['url']}")
    caption.extend(["",closing_speech(brand)+" "+HANDLES[brand],url,"",
     "Fotografías de archivo ilustrativas, con autor y licencias identificados.",
     "#ORBIUNO #NoticiasColombia" if brand=="orbiuno" else "#MyCar #AutosColombia",
     f"[{brand.upper()}-{DAY}-{STAMP}]"])
    cap="\n\n".join(caption)
    cap += "\n\nCréditos fotográficos y licencias, con recorte de imágenes: https://colombia-al-dia.pages.dev/"+brand+"-"+DAY+"-"+STAMP+".html"
    assert len(cap)<=2200
    (OUT/f"{brand}_caption.txt").write_text(cap,encoding="utf-8")
    (OUT/f"{brand}_media_credits.json").write_text(json.dumps(creds,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    # Dejar audios completos, crédito y fragmentos de la web accesibles con la edición.
    for i,c in enumerate(creds):
        shutil.copyfile(folder/c["file"],OUT/c["file"].replace("foto-","foto-"+brand+"-"))
        if logos[i]:
            shutil.copyfile(folder/logos[i],OUT/f"{brand}-logo-{i+1:02d}.png")
    for i in range(1,n_expected+1):
        full_file=full_audio/f"full{i:02d}.mp3"
        assert full_file.is_file() and full_file.stat().st_size>1000
        shutil.copyfile(full_file,OUT/f"{brand}-noticia-{i:02d}.mp3")
    safe=lambda x:html.escape(str(x),quote=True)
    articles=[]
    for i,(n,c) in enumerate(zip(items,creds),1):
        paragraphs="".join("<p>"+safe(p)+"</p>" for p in n["originalArticleTextEs"].split("\n\n"))
        im=f"/media/{DAY}/edicion-{STAMP}-{brand}/foto-"+brand+f"-{i:02d}.jpg"
        mp3=f"/media/{DAY}/edicion-{STAMP}-{brand}/"+brand+f"-noticia-{i:02d}.mp3"
        articles.append(f'<article><img src="{im}" alt="{safe(c["context"])}" loading="lazy"><h2>{i}. {safe(n["title"])}</h2>'
             f'<p><strong>{safe(n["source"])}</strong></p><audio controls src="{mp3}"></audio>'
             +paragraphs+f'<p><a href="{safe(n["url"])}">Fuente original</a></p>'
             f'<p class="credit">Foto de archivo: {safe(c["author"])} · {safe(c["license"])} · <a href="{safe(c["source"])}">Ficha y autoría</a>. {safe(c["context"])}</p></article>')
    page=f'''<!doctype html><html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{brand.upper()} · {LABEL}</title>
<style>body{{background:#0b2136;color:#fff;font:16px/1.55 system-ui;max-width:800px;margin:auto;padding:16px}}
a{{color:#6ce2df}}article{{background:#15304a;border-radius:16px;margin:20px 0;padding:18px}}
article img{{width:100%;height:auto;max-height:460px;object-fit:cover;border-radius:12px}}audio{{width:100%}}
.credit{{font-size:12px;color:#c8d3e2}}video{{width:100%;max-height:580px}}
</style></head><body><h1>{brand.upper()} Noticias · {LABEL}</h1>
<p>{n_expected} noticias verificadas, con fotos reales de archivo, créditos, lectura de cada nota y enlaces originales.</p>
<video controls playsinline src="/media/{DAY}/edicion-{STAMP}-{brand}/{final.name}"></video>
{''.join(articles)}<p>Más noticias: <a href="{url}">{url}</a></p></body></html>'''
    (OUT/f"{brand}_edition.html").write_text(page,encoding="utf-8")
    manifest={"brand":brand,"edition":DAY,"slot":SLOT,"newsCount":n_expected,
       "video":final.name,"duration":sec,"sha256":sha,
       "photoCredits":creds,"voice":"es-CO-SalomeNeural","voiceSpeed":1.25,
       "sourceUrls":[n["url"] for n in items],"imagesCount":len(creds),
       "logosCount":sum(bool(x) for x in logos),"sourceLabelsCount":n_expected,"audioSegments":n_expected+1,"openingSpeech":False,"openingCover":True,"openingCoverDuration":1.5,"fullNewsAudioFiles":n_expected,
       "published":False,"qa":"media_licenses_and_render_verified"}
    (OUT/f"{brand}_manifest.json").write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    (OUT/"selected_news.json").write_text(json.dumps({"editionDate":DAY,"editionSlot":SLOT,"brand":brand.upper(),"news":items},ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print("READY_TO_SYNC_WEB",brand,final.name,sec,sha,flush=True)
    return manifest

def main():
    from datetime import datetime
    from zoneinfo import ZoneInfo
    today = datetime.now(ZoneInfo("America/Bogota")).date()
    age = (today - date.fromisoformat(DAY)).days
    if age != 0 and not (BRAND == "orbiuno" and 1 <= age <= 7
                         and os.getenv("ORBIUNO_ARCHIVE_DAY") == DAY):
        raise ValueError("La fecha de producción no está autorizada")
    data=json.loads(RESEARCH.read_text(encoding="utf-8"))
    assert data["editionDate"]==DAY and data["editionSlot"]==SLOT
    assert data["brand"]==BRAND.upper() and data["editorialApproved"] is True
    assert not (OUT/"qa.json").exists(), "No duplicar la edición"
    from tools.editorial.orchestrator import reviewed_pool, history, BRANDS
    pool=reviewed_pool(data,BRAND,DAY,STAMP,history(ROOT,BRAND,DAY,STAMP))
    count=BRANDS[BRAND]
    if len(pool)<count:
        raise RuntimeError("Reservas editoriales válidas insuficientes; volver a investigar")
    print("REVIEWED_UNIQUE_POOL",BRAND,len(pool),flush=True)
    eligible = {id(story) for story in pool}
    primary = [story if id(story) in eligible else {"category": story.get("category") if isinstance(story,dict) else None}
               for story in data["news"]]
    reserves = [story for story in data.get("reserveNews",[]) if id(story) in eligible]
    audio_rejections = set()
    while True:
        try:
            m=compile_brand(BRAND,primary,reserves)
            break
        except StoryAudioFailure as exc:
            if not exc.urls - audio_rejections:
                raise
            audio_rejections.update(exc.urls)
            for url in sorted(exc.urls):
                print("CANDIDATE_REJECTED_AUDIO", url, flush=True)
            primary = [r if r.get("url") not in audio_rejections else {"category": r.get("category")} for r in primary]
            reserves = [r for r in reserves if r["url"] not in audio_rejections]
    if audio_rejections:
        (OUT/"audio_rejections.json").write_text(json.dumps(sorted(audio_rejections),indent=2)+"\n")
    (OUT/"qa.json").write_text(json.dumps({"readyForWebSync":True,"brands":{BRAND:{"video":m["video"],"sha256":m["sha256"],"duration":m["duration"]}}},indent=2)+"\n",encoding="utf-8")

if __name__=="__main__":
    main()
