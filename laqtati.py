#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
«لقطتي» Laqtati — نسخة GitHub المستقلة.

أمر واحد → نص عربي بالفصحى → لقطات فيديو حقيقية متحركة من Pixabay →
تعليق صوتي مجاني (edge-tts) → فيديو MP4 بمزامنة دقيقة.

لا تعتمد على أي حاسوب خاص: تعمل على GitHub Actions أو أي جهاز فيه
Python 3.11+ و ffmpeg. الأسرار تأتي من متغيرات البيئة فقط:
  PIXABAY_API_KEY      (إلزامي — مفتاح مجاني من pixabay.com)
  POLLINATIONS_API_KEY (لتوليد النص — مفتاح مجاني؛ بدونه قد يعمل ضمن حدّ يومي ضيق)
  LLM_API_KEY / LLM_BASE_URL / LLM_MODEL
                       (بديل اختياري: أي نموذج متوافق مع OpenAI، مثل Groq أو OpenRouter)

قواعد ثابتة: فصحى، بداية صادمة، حركة حقيقية لا صور، بلا ترجمة جارية،
ومدة كل مشهد = مدة صوته بالضبط.
"""
import argparse, asyncio, hashlib, json, os, re, ssl, subprocess, sys
import urllib.error, urllib.parse, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
FONT = ROOT / "assets" / "NotoSansArabic-Bold.ttf"
LOGO = ROOT / "assets" / "logo.webp"
DEFAULT_VOICE = "ar-SA-HamedNeural"

TYPES = {
    "true_story": "قصة حقيقية موثقة: وقائع معروفة فقط، لا تخترع أسماء أو أرقاماً أو حوارات؛ "
                  "إن لم تكن متأكداً من تفصيل فاحذفه. رجال فقط في الوصف والمشاهد، بلا نساء.",
    "question": "سؤال اجتماعي واحد يثير الفضول ويدعو للتعليق، بلا استفزاز أو إثارة فتنة.",
    "product_ad": "إعلان منتج: المشكلة أولاً، ثم المنتج حلاً، ثم دعوة واضحة للطلب. لا تخترع أسعاراً لم تُذكر في الأمر.",
    "platform": "شرح منصة أو خدمة: الميزة الأقوى أولاً، ثم كيف تعمل خطوة خطوة. لا تخترع أسعاراً لم تُذكر في الأمر.",
}
FEMALE_TAGS = {"woman", "women", "girl", "girls", "female", "lady", "mother",
               "wife", "daughter", "bride", "actress", "she", "her"}


def run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        sys.exit(f"FAILED: {' '.join(str(c) for c in cmd[:6])} ...\n{r.stderr[-1500:]}")
    return r


def probe(path):
    r = run(["ffprobe", "-v", "error", "-show_entries", "format=duration,size",
             "-show_entries", "stream=codec_type,width,height", "-of", "json", str(path)])
    return json.loads(r.stdout)


def duration_of(path):
    return float(probe(path)["format"]["duration"])


# --------------------------------------------------------------- توليد النص
def script_prompt(command, vtype, seconds):
    scenes = max(3, min(12, round(seconds / 9)))
    words = int(seconds * 2.1)  # نحو 2.1 كلمة/ثانية في التعليق العربي
    return f"""أنت كاتب فيديوهات قصيرة محترف. اكتب نص فيديو بالعربية الفصحى فقط، لا لهجة ولا كلمات أجنبية في النص المنطوق.

الأمر: {command}
النوع: {TYPES[vtype]}
المدة المستهدفة: {seconds} ثانية تقريباً، أي نحو {words} كلمة في {scenes} مشاهد.

قواعد ملزمة:
- أول جملة بداية صادمة: نتيجة مفاجئة أو خسارة أو رقم أو عقوبة، بلا مقدمات مثل «في هذا الفيديو».
- كل مشهد جملة أو جملتان قصيرتان تُنطقان في نحو 9 ثوانٍ.
- لكل مشهد كلمات بحث إنجليزية (2-4 كلمات) للقطة فيديو حقيقية من مكتبة لقطات عامة تمثل ما يُقال حرفياً وقابلاً للتصوير (مثال: "bank vault door", "man running street"). لا أسماء أشخاص ولا أماكن نادرة في كلمات البحث.
- بلا ترجمة على الشاشة، فالنص منطوق فقط.
- آخر مشهد خاتمة قوية أو سؤال للتعليقات.

أعد JSON فقط بلا أي نص آخر، بهذا الشكل بالضبط:
{{"title": "عنوان قصير صادم", "description": "وصف نشر من سطرين", "hashtags": ["#قصص_مشوقة", "#الجزائر"], "scenes": [{{"text": "نص المشهد المنطوق", "query": "english clip search"}}]}}"""


def _post_json(url, payload, headers, timeout=120):
    req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json",
                                          "User-Agent": "Laqtati/1.0", **headers})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def _extract_json(text):
    text = re.sub(r"^```(json)?|```$", "", text.strip(), flags=re.M)
    a, b = text.find("{"), text.rfind("}")
    if a < 0 or b <= a:
        raise ValueError("لا JSON في رد النموذج")
    return json.loads(text[a:b + 1])


def generate_script(command, vtype, seconds):
    """Pollinations أولاً (بمفتاح مجاني إن وجد)، ثم أي نموذج متوافق مع OpenAI.
    ملحوظة: GitHub Models أُغلق نهائياً في 30 يوليو 2026، فلا يُستعمل هنا."""
    prompt = script_prompt(command, vtype, seconds)
    messages = [{"role": "system", "content": "أعد JSON صالحاً فقط."},
                {"role": "user", "content": prompt}]
    errors, providers = [], []
    headers = {}
    if os.environ.get("POLLINATIONS_API_KEY"):
        headers["Authorization"] = f"Bearer {os.environ['POLLINATIONS_API_KEY']}"
    providers.append(("Pollinations", "https://gen.pollinations.ai/v1/chat/completions",
                      os.environ.get("POLLINATIONS_MODEL", "openai"), headers))
    providers.append(("Pollinations (العنوان القديم)", "https://text.pollinations.ai/openai",
                      "openai", headers))
    if os.environ.get("LLM_API_KEY") and os.environ.get("LLM_BASE_URL"):
        providers.insert(0, ("LLM مخصص",
                             os.environ["LLM_BASE_URL"].rstrip("/") + "/chat/completions",
                             os.environ.get("LLM_MODEL", "llama-3.3-70b-versatile"),
                             {"Authorization": f"Bearer {os.environ['LLM_API_KEY']}"}))
    for name, url, model, hdr in providers:
        try:
            data = _post_json(url, {"model": model, "messages": messages,
                                    "temperature": 0.7}, hdr)
            spec = _extract_json(data["choices"][0]["message"]["content"])
            if not spec.get("scenes"):
                raise ValueError("رد بلا مشاهد")
            spec["_text_source"] = name
            return spec
        except Exception as e:  # noqa: BLE001
            errors.append(f"{name}: {e}")
    sys.exit("تعذّر توليد النص تلقائياً:\n- " + "\n- ".join(errors) +
             "\nالحل: تأكد من سرّ POLLINATIONS_API_KEY (المجاني بلا مفتاح له حدّ يومي "
             "ضيق لكل عنوان شبكة)، أو ضع نصاً جاهزاً في خانة «نص جاهز» عند التشغيل.")

def parse_ready_script(text, command):
    """نص جاهز: سطر لكل مشهد، وبعده اختيارياً || كلمات بحث إنجليزية للقطة."""
    scenes = []
    text = text.replace("\\n", "\n")  # خانة GitHub سطر واحد: \n تفصل المشاهد
    for line in text.strip().splitlines():
        line = line.strip()
        if not line:
            continue
        if "||" in line:
            t, q = [p.strip() for p in line.split("||", 1)]
        else:
            t, q = line, ""
        scenes.append({"text": t, "query": q})
    if not scenes:
        sys.exit("النص الجاهز فارغ.")
    return {"title": command[:80] or "فيديو لقطتي", "description": command,
            "hashtags": ["#قصص_مشوقة", "#الجزائر"], "scenes": scenes,
            "_text_source": "نص جاهز من المستخدم"}


# --------------------------------------------------------------- الصوت
def _edge_compat():
    """توافق مع وكلاء شبكة يبدّلون الشهادات أو ترويسة الترقية (لا أثر له بلا وكيل)."""
    try:
        import certifi
        if os.environ.get("SSL_CERT_FILE"):
            certifi.where = lambda: os.environ["SSL_CERT_FILE"]
        from aiohttp import client as c
        from multidict import CIMultiDict, CIMultiDictProxy
        orig = c.ClientResponse.start

        async def start(self, connection):
            resp = await orig(self, connection)
            h = self._headers.get("Connection", "")
            if "upgrade" in [t.strip().lower() for t in h.split(",")] and h.strip().lower() != "upgrade":
                fixed = CIMultiDict(self._headers); fixed["Connection"] = "upgrade"
                self._headers = CIMultiDictProxy(fixed)
                self.__dict__.pop("headers", None)
                if isinstance(self.__dict__.get("_cache"), dict):
                    self.__dict__["_cache"].pop("headers", None)
            return resp
        c.ClientResponse.start = start
    except Exception:  # noqa: BLE001
        pass


def scene_voice(text, voice, cache_dir):
    key = hashlib.sha1(f"{voice}|{text}".encode()).hexdigest()[:16]
    out = cache_dir / f"voice_{key}.mp3"
    if out.exists() and out.stat().st_size > 1000:
        return out
    _edge_compat()
    import edge_tts
    proxy = next((os.environ[k] for k in ("https_proxy", "HTTPS_PROXY", "http_proxy", "HTTP_PROXY")
                  if os.environ.get(k)), None)
    kwargs = {"proxy": proxy} if proxy else {}
    for attempt in range(3):
        try:
            asyncio.run(edge_tts.Communicate(text, voice, **kwargs).save(str(out)))
            if out.exists() and out.stat().st_size > 1000:
                return out
        except Exception as e:  # noqa: BLE001
            if attempt == 2:
                sys.exit(f"فشل التعليق الصوتي ({voice}): {e}")
    return out


# --------------------------------------------------------------- اللقطات
def pixabay_search(query, orientation):
    key = os.environ.get("PIXABAY_API_KEY")
    if not key:
        sys.exit("لا يوجد PIXABAY_API_KEY. ضع مفتاح Pixabay المجاني سرّاً في "
                 "Settings ← Secrets and variables ← Actions (انظر README).")
    params = {"key": key, "q": query, "video_type": "film", "per_page": 30,
              "safesearch": "true"}
    if orientation in ("vertical", "horizontal"):
        params["orientation"] = orientation
    url = "https://pixabay.com/api/videos/?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": "Laqtati/1.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r).get("hits", [])


def best_file(hit, orientation):
    files = [v for v in hit.get("videos", {}).values() if v.get("url")]
    if not files:
        return None
    files.sort(key=lambda v: v.get("height", 0))
    target = 1920 if orientation == "vertical" else 1080
    return next((v for v in files if v.get("height", 0) >= target * 0.66), files[-1])


def pick_clip(query, orientation, need_s, used_ids, clips_dir, no_women):
    """اختيار آلي: مطابقة كلمات البحث مع وسوم اللقطة + مدة تكفي المشهد + لا تكرار.
    بلا فحص بالعين هنا — هذه حدود النسخة الآلية، مذكورة في README بصراحة."""
    queries = [query]
    words = query.split()
    if len(words) > 2:
        queries.append(" ".join(words[:2]))
    if words:
        queries.append(words[0])
    queries += ["city street people", "cinematic city"]
    for q in dict.fromkeys(x for x in queries if x):
        hits = pixabay_search(q, orientation)
        if len(hits) < 5:
            seen = {h["id"] for h in hits}
            hits += [h for h in pixabay_search(q, "all") if h["id"] not in seen]
        qtokens = set(re.findall(r"[a-z]+", q.lower()))

        def score(h):
            tags = set(re.findall(r"[a-z]+", h.get("tags", "").lower()))
            if no_women and tags & FEMALE_TAGS:
                return -999
            s = 3 * len(qtokens & tags)
            d = h.get("duration", 0)
            s += 4 if d >= need_s else (1 if d >= need_s * 0.7 else -3)
            s += 1 if d <= 40 else 0
            return s

        cands = sorted((h for h in hits if h["id"] not in used_ids and h.get("duration", 0) >= 4),
                       key=score, reverse=True)
        cands = [h for h in cands if score(h) > -100]
        if not cands:
            continue
        hit = cands[0]
        f = best_file(hit, orientation)
        dest = clips_dir / f"pixabay_{hit['id']}.mp4"
        if not dest.exists():
            req = urllib.request.Request(f["url"], headers={"User-Agent": "Laqtati/1.0"})
            with urllib.request.urlopen(req, timeout=180) as r, open(dest, "wb") as fh:
                while chunk := r.read(1 << 20):
                    fh.write(chunk)
        used_ids.add(hit["id"])
        return dest, {"query_used": q, "pixabay_id": hit["id"], "tags": hit.get("tags", ""),
                      "page": hit.get("pageURL", ""), "clip_duration": hit.get("duration")}
    sys.exit(f"لا لقطة مناسبة للبحث: {query}")


# --------------------------------------------------------------- بطاقة العنوان
def wrap(text, font, max_w):
    lines, cur = [], ""
    for w in text.split():
        t = f"{cur} {w}".strip()
        if font.getlength(t) <= max_w or not cur:
            cur = t
        else:
            lines.append(cur); cur = w
    if cur:
        lines.append(cur)
    return lines


def title_card(text, W, H, out):
    from PIL import Image, ImageDraw, ImageFont
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    max_w, size = int(W * 0.84), int(W * 0.10) if H > W else int(H * 0.12)
    while size > 24:
        font = ImageFont.truetype(str(FONT), size)
        ls = wrap(text, font, max_w)
        if all(font.getlength(t) <= max_w for t in ls) and len(ls) <= 4:
            break
        size -= 4
    pitch = int(size * 1.9)
    logo = Image.open(LOGO).convert("RGBA") if LOGO.exists() else None
    logo_h = 0
    if logo:
        s = int(min(W, H) * 0.26); logo.thumbnail((s, s))
        logo_h = logo.height + int(H * 0.025)
    total = pitch * len(ls) + logo_h
    cy, pad = H // 2, int(W * 0.05)
    d.rounded_rectangle([pad, cy - total // 2 - pad, W - pad, cy + total // 2 + pad],
                        radius=44, fill=(4, 10, 26, 165))
    y = cy - total // 2
    if logo:
        img.paste(logo, ((W - logo.width) // 2, y), logo); y += logo_h
    for i, line in enumerate(ls):
        d.text((W / 2, y + pitch * i + pitch / 2), line, font=font,
               fill=(242, 193, 78, 255), anchor="mm", direction="rtl", language="ar",
               stroke_width=3, stroke_fill=(0, 0, 0, 255))
    img.save(out)
    return out


# --------------------------------------------------------------- البناء
def render_segment(src, frames, W, H, fps, out):
    need, avail = frames / fps, duration_of(src)
    slow = f"setpts=PTS/{avail/need:.4f}," if 0 < avail < need and avail / need >= 0.7 else ""
    vf = (slow + f"scale={W}:{H}:force_original_aspect_ratio=increase,"
          f"crop={W}:{H},fps={fps},setsar=1")
    run(["ffmpeg", "-y", "-v", "error", "-stream_loop", "-1", "-i", str(src),
         "-vf", vf, "-frames:v", str(frames), "-an", "-c:v", "libx264",
         "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p", "-r", str(fps), str(out)])


def build(command, vtype="true_story", seconds=60, voice=DEFAULT_VOICE,
          orientation="vertical", ready_script="", outdir="output", fps=30):
    spec = parse_ready_script(ready_script, command) if ready_script.strip() \
        else generate_script(command, vtype, seconds)
    scenes = [s for s in spec["scenes"] if s.get("text")]
    W, H = (1080, 1920) if orientation == "vertical" else (1920, 1080)
    outdir = Path(outdir); (outdir / "work/cache").mkdir(parents=True, exist_ok=True)
    (outdir / "work/clips").mkdir(parents=True, exist_ok=True)
    work = outdir / "work"
    print(f"العنوان: {spec['title']} | المشاهد: {len(scenes)} | مصدر النص: {spec.get('_text_source')}")

    infos, t, used = [], 0.0, set()
    for i, sc in enumerate(scenes):
        v = scene_voice(sc["text"], voice, work / "cache")
        d = duration_of(v)
        clip, meta = pick_clip(sc.get("query") or "cinematic city", orientation, d + 0.5,
                               used, work / "clips", no_women=(vtype == "true_story"))
        infos.append({"i": i, "scene": sc, "voice": v, "voice_s": d, "start_s": t,
                      "clip": clip, "meta": meta})
        t += d
        print(f"مشهد {i+1}/{len(scenes)}: صوت {d:.2f}ث — لقطة {meta['pixabay_id']} "
              f"({meta['query_used']})")
    total = t
    bounds = [round(i["start_s"] * fps) for i in infos] + [round(total * fps)]
    trans_f = round(0.4 * fps) if len(scenes) > 1 else 0

    segs = []
    for i, inf in enumerate(infos):
        frames = bounds[i + 1] - bounds[i] + (trans_f if i < len(scenes) - 1 else 0)
        seg = work / f"seg{i+1:02d}.mp4"
        render_segment(inf["clip"], frames, W, H, fps, seg)
        inf["timeline_s"] = (bounds[i + 1] - bounds[i]) / fps
        segs.append(seg)

    inputs, fc = [], []
    for s in segs:
        inputs += ["-i", str(s)]
    n = len(segs)
    if n == 1 or not trans_f:
        fc.append("[0:v]null[vbase]" if n == 1 else
                  "".join(f"[{i}:v]" for i in range(n)) + f"concat=n={n}:v=1:a=0[vbase]")
    else:
        prev = "[0:v]"
        for i in range(1, n):
            lbl = "[vbase]" if i == n - 1 else f"[vx{i}]"
            fc.append(f"{prev}[{i}:v]xfade=transition=fade:duration={trans_f/fps:.4f}"
                      f":offset={bounds[i]/fps:.4f}{lbl}")
            prev = lbl
    card_png = title_card(spec["title"], W, H, work / "title_card.png")
    secs = min(3.0, total)
    inputs += ["-loop", "1", "-t", str(total), "-i", str(card_png)]
    fc.append(f"[{n}:v]format=rgba,fade=t=in:st=0:d=0.3:alpha=1,"
              f"fade=t=out:st={max(secs-0.4,0):.2f}:d=0.4:alpha=1[card]")
    fc.append(f"[vbase][card]overlay=0:0:enable='lt(t,{secs})'[vout]"); n += 1

    voice_wav = work / "voice_full.wav"
    vcmd = ["ffmpeg", "-y", "-v", "error"]
    for inf in infos:
        vcmd += ["-i", str(inf["voice"])]
    vfc = "".join(f"[{i}:a]aresample=48000,aformat=channel_layouts=stereo[a{i}];"
                  for i in range(len(infos)))
    vfc += "".join(f"[a{i}]" for i in range(len(infos))) + f"concat=n={len(infos)}:v=0:a=1[v]"
    run(vcmd + ["-filter_complex", vfc, "-map", "[v]", str(voice_wav)])
    inputs += ["-i", str(voice_wav)]
    fc.append(f"[{n}:a]alimiter=limit=0.95[aout]")

    out = outdir / "laqtati_video.mp4"
    run(["ffmpeg", "-y", "-v", "error"] + inputs +
        ["-filter_complex", ";".join(fc), "-map", "[vout]", "-map", "[aout]",
         "-t", f"{bounds[-1]/fps:.4f}", "-c:v", "libx264", "-preset", "medium",
         "-crf", "20", "-pix_fmt", "yuv420p", "-r", str(fps),
         "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(out)])

    tags = " ".join(spec.get("hashtags") or ["#قصص_مشوقة", "#الجزائر"])
    (outdir / "caption.md").write_text(
        f"# {spec['title']}\n\n{spec.get('description','')}\n\n{tags}\n\n"
        "---\nنص التعليق:\n" + "\n".join(s["text"] for s in scenes) +
        "\n\nلقطات الفيديو من Pixabay (رخصة Pixabay):\n" +
        "\n".join(f"- {i['meta']['page']}" for i in infos) + "\n", encoding="utf-8")
    pr = probe(out)
    v = next(s for s in pr["streams"] if s["codec_type"] == "video")
    report = {"title": spec["title"], "command": command, "type": vtype,
              "text_source": spec.get("_text_source"), "voice": voice,
              "duration_s": round(float(pr["format"]["duration"]), 3),
              "width": v["width"], "height": v["height"],
              "size_mb": round(int(pr["format"]["size"]) / 1e6, 2),
              "has_audio": any(s["codec_type"] == "audio" for s in pr["streams"]),
              "scenes": len(infos), "real_motion_scenes": len(infos), "captions": False,
              "scene_sync": [{"scene": i["i"] + 1, "start_s": round(i["start_s"], 3),
                              "voice_s": round(i["voice_s"], 3),
                              "timeline_s": round(i["timeline_s"], 3),
                              "diff_ms": round((i["timeline_s"] - i["voice_s"]) * 1000),
                              "text": i["scene"]["text"], **i["meta"]} for i in infos]}
    (outdir / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2),
                                        encoding="utf-8")
    print(json.dumps({k: report[k] for k in ("title", "duration_s", "scenes", "size_mb",
                                             "has_audio", "text_source")}, ensure_ascii=False))
    return report


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="لقطتي — فيديو من أمر واحد")
    ap.add_argument("--command", required=True)
    ap.add_argument("--type", default="true_story", choices=list(TYPES))
    ap.add_argument("--seconds", type=int, default=60)
    ap.add_argument("--voice", default=DEFAULT_VOICE)
    ap.add_argument("--orientation", default="vertical", choices=["vertical", "horizontal"])
    ap.add_argument("--script", default="", help="نص جاهز: سطر لكل مشهد || كلمات بحث")
    ap.add_argument("--script-file", default="")
    ap.add_argument("--outdir", default="output")
    a = ap.parse_args()
    ready = Path(a.script_file).read_text(encoding="utf-8") if a.script_file else a.script
    build(a.command, a.type, a.seconds, a.voice, a.orientation, ready, a.outdir)
