#!/usr/bin/env python3
"""Instagram-Posting fuer @hand_hund_ ueber die offizielle Instagram-API (Instagram-Login).

Der Token steht NICHT in diesem Skript. Der Proxy der Cloud-Umgebung setzt den
Header "Authorization: Bearer IGAA..." fuer graph.facebook.com automatisch (Systemnutzer-Token, Unified Login).

Aufbau eines Beitrags:  posts/<id>/post.json  +  Bild-/Videodateien im selben Ordner.
Die Dateien muessen oeffentlich unter  <media_base_url>/<id>/<datei>  erreichbar sein.

Befehle:
  check                 Verbindung und Konto pruefen (veroeffentlicht nichts)
  quota                 Wie viele API-Posts in den letzten 24 h noch frei sind
  list                  Alle Beitraege mit Status anzeigen
  validate <id>         Dateien, Formate, Caption und oeffentliche URLs pruefen
  prepare <id>          Container bei Instagram anlegen, aber NICHT veroeffentlichen
  publish <id> --yes    Sofort veroeffentlichen (nur wenn "approved": true)
  due [--dry-run]       Alle faelligen, freigegebenen Beitraege veroeffentlichen
"""
import json, os, sys, time, datetime as dt, pathlib, urllib.parse
import requests

API = "https://graph.facebook.com/v23.0"
ROOT = pathlib.Path(__file__).resolve().parent
POSTS = ROOT / "posts"
CONFIG = json.loads((ROOT / "config.json").read_text()) if (ROOT / "config.json").exists() else {}
MEDIA_BASE = CONFIG.get("media_base_url", "").rstrip("/")
# Wie lange nach dem geplanten Termin ein Beitrag noch automatisch nachgeholt wird
LATE_WINDOW_H = CONFIG.get("late_window_hours", 6)

S = requests.Session()
S.headers["User-Agent"] = "strickpfoten-planer/1.0"


class IGError(Exception):
    pass


def api(method, path, **params):
    r = S.request(method, f"{API}/{path}", params=params if method == "GET" else None,
                  data=params if method != "GET" else None, timeout=60)
    try:
        body = r.json()
    except ValueError:
        raise IGError(f"HTTP {r.status_code}: {r.text[:300]}")
    if "error" in body:
        e = body["error"]
        raise IGError(f"Fehler {e.get('code')}/{e.get('error_subcode', '-')}: {e.get('message')}")
    return body


IG_ID = CONFIG.get("ig_user_id", "17841447436936594")  # @hand_hund_


def me():
    info = api("GET", IG_ID, fields="id,username,media_count,followers_count")
    info["user_id"] = info["id"]
    return info


def load(pid):
    f = POSTS / pid / "post.json"
    if not f.exists():
        raise SystemExit(f"Kein Beitrag {pid} ({f})")
    return json.loads(f.read_text())


def save(pid, post):
    (POSTS / pid / "post.json").write_text(json.dumps(post, ensure_ascii=False, indent=2) + "\n")


def url_for(pid, name):
    if not MEDIA_BASE:
        raise SystemExit("media_base_url fehlt in config.json")
    return f"{MEDIA_BASE}/{urllib.parse.quote(pid)}/{urllib.parse.quote(name)}"


def full_caption(post):
    cap = "\n".join(l.rstrip() for l in post.get("caption", "").strip().splitlines())
    tags = post.get("hashtags", "").strip()
    return f"{cap}\n\n{tags}" if tags else cap


# ---------- Pruefen ----------

def validate(pid, check_urls=True):
    post = load(pid)
    problems = []
    kind = post.get("type")
    files = post.get("media", [])
    if kind not in ("IMAGE", "CAROUSEL", "REELS"):
        problems.append(f"type muss IMAGE, CAROUSEL oder REELS sein, ist {kind!r}")
    if kind == "CAROUSEL" and not 2 <= len(files) <= 10:
        problems.append(f"Karussell braucht 2 bis 10 Dateien, hat {len(files)}")
    if kind in ("IMAGE", "REELS") and len(files) != 1:
        problems.append(f"{kind} braucht genau 1 Datei, hat {len(files)}")
    cap = full_caption(post)
    if len(cap) > 2200:
        problems.append(f"Caption zu lang ({len(cap)} von 2200 Zeichen)")
    max_tags = CONFIG.get("max_hashtags", 5)
    n_tags = len([w for w in cap.split() if w.startswith("#")])
    if n_tags > max_tags:
        problems.append(f"{n_tags} Hashtags, Instagram erlaubt hoechstens {max_tags}")
    try:
        dt.datetime.fromisoformat(post["publish_at"])
    except Exception:
        problems.append("publish_at fehlt oder ist kein ISO-Datum mit Zeitzone")

    names = list(files) + ([post["cover"]] if post.get("cover") else [])
    for name in names:
        p = POSTS / pid / name
        if not p.exists():
            problems.append(f"Datei fehlt: {name}")
            continue
        size = p.stat().st_size
        if name.lower().endswith((".jpg", ".jpeg")):
            if size > 8 * 1024 * 1024:
                problems.append(f"{name}: groesser als 8 MB")
            try:
                from PIL import Image
                with Image.open(p) as im:
                    if im.format != "JPEG":
                        problems.append(f"{name}: ist kein echtes JPEG ({im.format})")
                    ratio = im.width / im.height
                    if name != post.get("cover") and not 0.8 - 0.01 <= ratio <= 1.91:
                        problems.append(f"{name}: Seitenverhaeltnis {im.width}x{im.height} nicht zwischen 4:5 und 1.91:1")
            except ImportError:
                pass
        elif name.lower().endswith((".mp4", ".mov")):
            if size > 300 * 1024 * 1024:
                problems.append(f"{name}: groesser als 300 MB")
        else:
            problems.append(f"{name}: nur JPEG, MP4 oder MOV erlaubt")
        if check_urls:
            u = url_for(pid, name)
            try:
                r = S.head(u, timeout=30, allow_redirects=True)
                if r.status_code != 200:
                    problems.append(f"{name}: oeffentliche URL antwortet mit {r.status_code} ({u})")
            except requests.RequestException as e:
                problems.append(f"{name}: URL nicht erreichbar ({e})")
    return post, problems


# ---------- Instagram-Ablauf ----------

def wait_ready(cid, label, timeout=600):
    start = time.time()
    while True:
        st = api("GET", cid, fields="status_code,status").get("status_code")
        if st == "FINISHED":
            return
        if st in ("ERROR", "EXPIRED"):
            info = api("GET", cid, fields="status")
            raise IGError(f"{label}: Container {st} ({info.get('status')})")
        if time.time() - start > timeout:
            raise IGError(f"{label}: Verarbeitung dauert zu lange (Status {st})")
        time.sleep(5 if st == "IN_PROGRESS" else 3)


def create_container(uid, pid, post):
    kind, files = post["type"], post["media"]
    caption = full_caption(post)
    if kind == "IMAGE":
        cid = api("POST", f"{uid}/media", image_url=url_for(pid, files[0]), caption=caption)["id"]
    elif kind == "REELS":
        params = dict(media_type="REELS", video_url=url_for(pid, files[0]), caption=caption,
                      share_to_feed="true")
        if post.get("cover"):
            params["cover_url"] = url_for(pid, post["cover"])
        tags = post.get("user_tags", {}).get(files[0])
        if tags:
            params["user_tags"] = json.dumps(tags)
        cid = api("POST", f"{uid}/media", **params)["id"]
    else:
        children = []
        for name in files:
            is_video = name.lower().endswith((".mp4", ".mov"))
            p = dict(is_carousel_item="true")
            if is_video:
                p.update(media_type="VIDEO", video_url=url_for(pid, name))
            else:
                p["image_url"] = url_for(pid, name)
                tags = post.get("user_tags", {}).get(name)
                if tags:
                    p["user_tags"] = json.dumps(tags)
            c = api("POST", f"{uid}/media", **p)["id"]
            wait_ready(c, name)
            children.append(c)
            print(f"  Teil {len(children)}/{len(files)} hochgeladen: {name}")
        cid = api("POST", f"{uid}/media", media_type="CAROUSEL",
                  children=",".join(children), caption=caption)["id"]
    wait_ready(cid, pid)
    return cid


def publish(pid, post):
    if not post.get("approved"):
        raise SystemExit(f"{pid} ist nicht freigegeben (approved: false). Nichts veroeffentlicht.")
    if post.get("published"):
        raise SystemExit(f"{pid} ist schon veroeffentlicht: {post['published'].get('permalink')}")
    _, problems = validate(pid)
    if problems:
        raise SystemExit(f"{pid} nicht veroeffentlicht, Probleme:\n- " + "\n- ".join(problems))
    uid = me()["user_id"]
    cid = create_container(uid, pid, post)
    mid = api("POST", f"{uid}/media_publish", creation_id=cid)["id"]
    link = api("GET", mid, fields="permalink").get("permalink")
    post["published"] = {"media_id": mid, "permalink": link,
                         "at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}
    save(pid, post)
    print(f"VEROEFFENTLICHT {pid}: {link}")
    return link


# ---------- Befehle ----------

def all_posts():
    return sorted(p.name for p in POSTS.iterdir() if (p / "post.json").exists()) if POSTS.exists() else []


def main(argv):
    if not argv:
        print(__doc__); return 0
    cmd, rest = argv[0], argv[1:]
    if cmd == "check":
        info = me()
        print(json.dumps(info, indent=2))
        print("Verbindung ok.")
    elif cmd == "quota":
        uid = me()["user_id"]
        print(json.dumps(api("GET", f"{uid}/content_publishing_limit", fields="config,quota_usage"), indent=2))
    elif cmd == "list":
        for pid in all_posts():
            p = load(pid)
            state = "VEROEFFENTLICHT" if p.get("published") else ("freigegeben" if p.get("approved") else "wartet auf Okay")
            print(f"{p.get('publish_at','?'):27} {p.get('type','?'):9} {state:16} {pid}")
    elif cmd == "validate":
        _, problems = validate(rest[0], check_urls="--offline" not in rest)
        print("Alles ok." if not problems else "Probleme:\n- " + "\n- ".join(problems))
        return 1 if problems else 0
    elif cmd == "prepare":
        pid = rest[0]
        post, problems = validate(pid)
        if problems:
            print("Probleme:\n- " + "\n- ".join(problems)); return 1
        cid = create_container(me()["user_id"], pid, post)
        print(f"Container {cid} ist fertig verarbeitet. NICHT veroeffentlicht; er verfaellt nach 24 h von selbst.")
    elif cmd == "publish":
        if "--yes" not in rest:
            raise SystemExit("Zum Veroeffentlichen: publish <id> --yes")
        publish(rest[0], load(rest[0]))
    elif cmd == "due":
        dry = "--dry-run" in rest
        now = dt.datetime.now(dt.timezone.utc)
        failed = 0
        for pid in all_posts():
            p = load(pid)
            if p.get("published") or not p.get("approved"):
                continue
            when = dt.datetime.fromisoformat(p["publish_at"])
            if when > now:
                continue
            if now - when > dt.timedelta(hours=LATE_WINDOW_H):
                print(f"UEBERSPRUNGEN {pid}: Termin {when} liegt mehr als {LATE_WINDOW_H} h zurueck")
                continue
            if dry:
                print(f"WAERE FAELLIG {pid}"); continue
            try:
                publish(pid, p)
            except (IGError, SystemExit, requests.RequestException) as e:
                failed += 1
                print(f"FEHLER {pid}: {e}")
        return 1 if failed else 0
    else:
        print(__doc__); return 2
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except IGError as e:
        print(f"Instagram-API: {e}"); sys.exit(1)
