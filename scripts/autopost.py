"""check | render | post [--dry-run | --draft]"""
import csv, hashlib, io, json, os, shutil, sys, urllib.request
from datetime import datetime, date, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
import yaml
from make_reel import render

ROOT = Path(__file__).resolve().parent.parent
CFG = yaml.safe_load((ROOT / "assets/config.yaml").read_text())
CONTENT = yaml.safe_load((ROOT / "assets/content.yaml").read_text())
def load_reels():
    """If assets/reels.csv exists it replaces the reels in content.yaml: row N = reel slot N."""
    f = ROOT / "assets/reels.csv"
    if not f.exists():
        return CONTENT["reels"]
    text = f.read_text(encoding="utf-8-sig")
    delim = "\t" if text.splitlines()[0].count("\t") >= 3 else ","  # accept comma or tab files
    with io.StringIO(text, newline="") as fh:
        return [{"title": r["title"].strip(), "video": r["file"].strip(), "caption": r["caption"].strip(),
                 "offer": r.get("offer", "").strip().lower() in ("yes", "y", "true", "1")} for r in csv.DictReader(fh, delimiter=delim)]


CONTENT["reels"] = load_reels()
OFFER_LAST = CFG.get("offer_last_day")
if OFFER_LAST and not isinstance(OFFER_LAST, date):
    OFFER_LAST = date.fromisoformat(str(OFFER_LAST))
BANNED = ["guaranteed profit", "risk-free", "risk free", "get rich", "100% win", "passive income", "quit your job"]
TEXT_CHANNELS = {"x": "twitter", "threads": "threads"}
REEL_CHANNELS = {"instagram": "instagram", "tiktok": "tiktok", "facebook": "facebook", "youtube": "youtube"}
QUEUE_CAP = 10
NOW = datetime.now(timezone.utc)


def slots(kind):
    """Yield (due time in UTC, index, item); position in the list decides the date."""
    times = CFG["text_times" if kind == "texts" else "reel_times"]
    tz = ZoneInfo(CFG["timezone"])
    start = CFG["start_date"]
    start = start if isinstance(start, date) else date.fromisoformat(start)
    for i, item in enumerate(CONTENT[kind]):
        day, n = divmod(i, len(times))
        hh, mm = map(int, times[n].split(":"))
        yield datetime.combine(start + timedelta(day), time(hh, mm), tz).astimezone(timezone.utc), i, item


def reel_name(item):
    key = json.dumps([item, CFG["handle"]], sort_keys=True)
    return hashlib.sha1(key.encode()).hexdigest()[:16] + ".mp4"


MISSING_OK = []


def video_path(name):
    """Find a reel video by file name: assets/videos first, then any folder inside assets."""
    direct = ROOT / "assets/videos" / name
    if direct.is_file():
        return direct
    found = sorted((ROOT / "assets").rglob(name))
    return found[0] if found else None


def has_video(item):
    return not (isinstance(item, dict) and item.get("video")) or video_path(item["video"]) is not None


def check():
    errors = []
    for i, t in enumerate(CONTENT["texts"], 1):
        if len(t) > 280:
            errors.append(f"text {i}: {len(t)} characters (max 280)")
    if len(set(CONTENT["texts"])) != len(CONTENT["texts"]):
        errors.append("texts contain duplicates")
    for i, r in enumerate(CONTENT["reels"], 1):
        cap = r.get("caption", "")
        if "not financial advice" not in cap.lower():
            errors.append(f"reel {i}: caption must say 'not financial advice'")
        if len(cap) > 2200:
            errors.append(f"reel {i}: caption over 2200 characters")
        if any(b in cap.lower() for b in BANNED):
            errors.append(f"reel {i}: caption has a banned income or guarantee claim")
        if r.get("offer") and "NEWYEAR50" not in cap:
            errors.append(f"reel {i}: offer reel caption must contain the code NEWYEAR50")
        if r.get("video"):
            if video_path(r["video"]) is None:
                MISSING_OK.append(r["video"])
        elif len(r["title"]) > 90 or not 3 <= len(r["slides"]) <= 5 or any(len(s) > 90 for s in r["slides"]):
            errors.append(f"reel {i}: needs title <=90, 3-5 slides of <=90 characters")
    unknown = set(CFG["channels"]) - set(TEXT_CHANNELS) - set(REEL_CHANNELS)
    if unknown:
        errors.append(f"unknown channels: {unknown}")
    if errors:
        sys.exit("\n".join(errors))
    if MISSING_OK:
        print(f"NOTE: {len(MISSING_OK)} videos not uploaded yet ({MISSING_OK[0]} ... {MISSING_OK[-1]}); their slots are skipped until they are in assets/videos")
    print(f"OK: {len(CONTENT['texts'])} texts, {len(CONTENT['reels'])} reels")


def render_window():
    out = ROOT / "public"
    out.mkdir(exist_ok=True)
    (out / "index.html").write_text("media")
    # Pages replaces the whole site, so include everything Buffer may still need to fetch.
    for due, i, item in slots("reels"):
        if NOW - timedelta(days=2) <= due <= NOW + timedelta(days=7):
            if not has_video(item):
                continue
            target = out / "reels" / reel_name(item)
            if item.get("video"):
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(video_path(item["video"]), target)
            else:
                render(item["slides"], CFG["handle"], i, target)
            print("rendered", item["title"])


def api(query, variables=None):
    req = urllib.request.Request(
        "https://api.buffer.com",
        data=json.dumps({"query": query, "variables": variables or {}}).encode(),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {os.environ['BUFFER_API_KEY']}",
                 "User-Agent": "social-autopilot"})
    with urllib.request.urlopen(req, timeout=60) as res:
        body = json.load(res)
    if body.get("errors"):
        raise RuntimeError(json.dumps(body["errors"]))
    return body["data"]


def channel_ids():
    found = {}
    for org in api("{ account { organizations { id } } }")["account"]["organizations"]:
        q = "query($input: ChannelsInput!) { channels(input: $input) { id service } }"
        for c in api(q, {"input": {"organizationId": org["id"]}})["channels"]:
            found.setdefault(c["service"], (org["id"], c["id"]))
    return found


def existing_posts(org, channel):
    q = """query($input: PostsInput!, $after: String) { posts(input: $input, first: 100, after: $after) {
             edges { node { status dueAt } } pageInfo { hasNextPage endCursor } } }"""
    flt = {"channelIds": [channel], "status": ["scheduled", "sending", "sent", "error"],
           "dueAt": {"start": (NOW - timedelta(days=1)).isoformat()}}
    nodes, after = [], None
    while True:
        page = api(q, {"input": {"organizationId": org, "filter": flt}, "after": after})["posts"]
        nodes += [e["node"] for e in page["edges"]]
        if not page["pageInfo"]["hasNextPage"]:
            return nodes
        after = page["pageInfo"]["endCursor"]


def build_input(name, channel, due, item, draft):
    data = {"channelId": channel, "schedulingType": "automatic", "mode": "customScheduled",
            "dueAt": due.strftime("%Y-%m-%dT%H:%M:%S.000Z")}
    if draft:
        data["saveToDraft"] = True
    if name in TEXT_CHANNELS:
        data["text"] = item
        return data
    data["text"] = item["caption"]
    base = os.environ.get("MEDIA_BASE_URL", "https://example.invalid").rstrip("/")
    data["assets"] = [{"video": {"url": f"{base}/reels/{reel_name(item)}"}}]
    meta = {"instagram": {"type": "reel", "shouldShareToFeed": True},
            "facebook": {"type": "reel"},
            "tiktok": {"title": item["title"]},
            "youtube": {"title": item["title"], "categoryId": str(CFG["youtube_category_id"]),
                        "privacy": "public", "madeForKids": False}}[name]
    data["metadata"] = {name: meta}
    return data


CREATE = """mutation($input: CreatePostInput!) { createPost(input: $input) {
  ... on PostActionSuccess { post { id } } ... on MutationError { message } } }"""


def post(dry, draft):
    ids = {} if dry else channel_ids()
    failed = False
    for name in CFG["channels"]:
        kind = "texts" if name in TEXT_CHANNELS else "reels"
        service = TEXT_CHANNELS.get(name) or REEL_CHANNELS[name]
        upcoming = [s for s in slots(kind) if s[0] > NOW + timedelta(minutes=15)]
        if not upcoming or upcoming[-1][0] < NOW + timedelta(days=3):
            print(f"Content runs out soon for {name}: add more {kind}")
            failed = True
        taken, queued = set(), 0
        if not dry:
            if service not in ids:
                print(f"{name}: not connected in Buffer")
                failed = True
                continue
            for p in existing_posts(*ids[service]):
                if p["dueAt"]:
                    taken.add(datetime.fromisoformat(p["dueAt"].replace("Z", "+00:00")).replace(second=0, microsecond=0))
                queued += p["status"] == "scheduled"
                if p["status"] == "error":
                    print(f"{name}: a post failed to publish, check Buffer")
                    failed = True
        for due, _, item in upcoming:
            if queued >= (1 if draft else QUEUE_CAP):
                break
            if kind == "reels" and not has_video(item):
                continue  # video not uploaded yet
            if kind == "reels" and OFFER_LAST and isinstance(item, dict) and item.get("offer") \
                    and due.astimezone(ZoneInfo(CFG["timezone"])).date() > OFFER_LAST:
                continue  # never promote the sale after it ends
            if due in taken or (kind == "reels" and due > NOW + timedelta(days=7)):
                continue
            data = build_input(name, "DRY" if dry else ids[service][1], due, item, draft)
            if dry:
                print(name, data["dueAt"], data["text"][:50])
            else:
                result = api(CREATE, {"input": data})["createPost"]
                if "message" in result:
                    print(f"{name}: {result['message']}")
                    failed = True
                    break
                print(f"{name}: {'draft' if draft else 'queued'} for {data['dueAt']}")
            queued += 1
    # A failed run makes GitHub email the repository owner.
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "check"
    if cmd == "check":
        check()
    elif cmd == "render":
        check()
        render_window()
    elif cmd == "post":
        post("--dry-run" in sys.argv, "--draft" in sys.argv)
    else:
        sys.exit(__doc__)
