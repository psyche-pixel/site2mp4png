#!/usr/bin/env python3
"""
site2mp4 - capture a website (and its admin dashboard) as videos + screenshots.

Outputs (zipped to site2mp4-results.zip):
  videos/home.mp4          scroll-through of the index page
  videos/about.mp4         scroll-through of the main "About" page found in the menu
  videos/dashboard.mp4     scroll-through of the dashboard (after login)
  screenshots/site/*.png   30-50 most relevant pages of the public site
  screenshots/dashboard/*.png   every dashboard page found (up to 30)
  report.txt               what was found / skipped / failed

Env vars:
  URL            index URL (may be nested in a subfolder)             [required]
  MODE           mobile | desktop                                      [mobile]
  DASH_URL       dashboard/login URL; blank = auto-detect              []
  DASH_USER      dashboard username / email                            []
  DASH_PASS      dashboard password                                    []
  SITE_MIN/SITE_MAX   screenshot range for the public site            [30 / 50]
  DASH_MAX       max dashboard screenshots                             [30]
"""
import glob, os, re, shutil, subprocess, sys, heapq, itertools, zipfile
from urllib.parse import urljoin, urlparse, urlunparse, parse_qsl, urlencode
from playwright.sync_api import sync_playwright

URL = os.environ["URL"].strip()
MOBILE = os.environ.get("MODE", "mobile").strip() == "mobile"
DASH_URL = os.environ.get("DASH_URL", "").strip()
DASH_USER = os.environ.get("DASH_USER", "")
DASH_PASS = os.environ.get("DASH_PASS", "")
SITE_MIN = int(os.environ.get("SITE_MIN") or 30)
SITE_MAX = int(os.environ.get("SITE_MAX") or 50)
DASH_MAX = int(os.environ.get("DASH_MAX") or 30)

W, H = (390, 844) if MOBILE else (1280, 720)
UA = ("Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/124.0.0.0 Mobile Safari/537.36") if MOBILE else (
      "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/124.0.0.0 Safari/537.36")

OUT = "out"
VID_DIR, SS_SITE, SS_DASH = f"{OUT}/videos", f"{OUT}/screenshots/site", f"{OUT}/screenshots/dashboard"
for d in (VID_DIR, SS_SITE, SS_DASH):
    os.makedirs(d, exist_ok=True)

REPORT = []
def log(msg):
    print(msg, flush=True)
    REPORT.append(msg)

# ----------------------------------------------------------------- URL helpers
SKIP_EXT = re.compile(r"\.(pdf|zip|rar|7z|docx?|xlsx?|pptx?|csv|jpe?g|png|gif|webp|svg|ico|mp[34]|webm|avi|mov|css|js|json|xml|txt)$", re.I)
# never visit these anywhere (state-changing or file-producing links)
DANGEROUS = re.compile(r"(logout|log-out|signout|sign-out|delete|remove|destroy|unsubscribe|download|export|print|/actions?/|/handlers?/|/cron/|mailto:|tel:|javascript:)", re.I)
LOGINISH = re.compile(r"(login|log-in|signin|sign-in|register|signup|sign-up|forgot|reset-password|lock\.php|2fa)", re.I)
ADMIN_SEGS = {"dashboard", "admin", "backend", "wp-admin", "administrator", "cpanel"}


def norm(url):
    p = urlparse(url)
    q = [(k, v) for k, v in parse_qsl(p.query) if not k.lower().startswith(("utm_", "fbclid", "gclid"))]
    path = p.path or "/"
    return urlunparse((p.scheme, p.netloc.lower(), path.rstrip("/") if path != "/" else "/", "", urlencode(q), ""))


def dir_of(url):
    """Directory of a URL: https://x.com/sub/index.php -> https://x.com/sub/"""
    p = urlparse(url)
    path = p.path
    if not path.endswith("/"):
        last = path.rsplit("/", 1)[-1]
        path = path[: -len(last)] if "." in last or last == "" else path + "/"
    return urlunparse((p.scheme, p.netloc, path, "", "", ""))


def in_scope(url, scope):
    return norm(url).startswith(norm(scope).rstrip("/")) and urlparse(url).netloc == urlparse(scope).netloc


def slug(url, base):
    rel = norm(url)[len(norm(base).rstrip("/")):].strip("/") or "home"
    rel = re.sub(r"\.(php|html?|aspx?)", "", rel)
    return re.sub(r"[^a-zA-Z0-9]+", "-", rel).strip("-").lower()[:60] or "home"


# ----------------------------------------------------------------- page helpers
SCROLL_JS = """
async (ms) => {
  const start = performance.now();
  while (true) {
    const p = Math.min((performance.now() - start) / ms, 1);
    const max = document.documentElement.scrollHeight - innerHeight;
    window.scrollTo({ top: max * p, behavior: 'instant' });
    if (p >= 1) break;
    await new Promise(r => requestAnimationFrame(r));
  }
}
"""
LAZY_JS = """
async () => {
  const step = Math.max(innerHeight * 0.8, 300);
  for (let y = 0; y < document.documentElement.scrollHeight; y += step) {
    window.scrollTo(0, y);
    await new Promise(r => setTimeout(r, 120));
  }
  window.scrollTo(0, 0);
}
"""
LINKS_JS = """
() => [...document.querySelectorAll('a[href]')].map(a => ({
  href: a.href,
  text: (a.innerText || a.getAttribute('aria-label') || a.title || '').trim().replace(/\\s+/g, ' ').slice(0, 80),
  nav: !!a.closest('nav, header, aside, .sidebar, .menu, .navbar, [class*=menu], [class*=nav], [id*=menu], [id*=nav]'),
}))
"""


def settle(page, preloader=False):
    if preloader:
        page.wait_for_timeout(4000)
    for state, t in (("load", 30000), ("networkidle", 10000)):
        try:
            page.wait_for_load_state(state, timeout=t)
        except Exception:
            pass
    page.wait_for_timeout(1200)


def get_links(page):
    try:
        return page.evaluate(LINKS_JS)
    except Exception:
        return []


def shoot(page, path):
    try:
        page.evaluate(LAZY_JS)
        page.wait_for_timeout(500)
        h = page.evaluate("document.documentElement.scrollHeight")
        if h > 12000:  # cap absurdly long pages
            page.screenshot(path=path, clip={"x": 0, "y": 0, "width": W, "height": 12000}, full_page=True)
        else:
            page.screenshot(path=path, full_page=True)
        return True
    except Exception as e:
        log(f"   screenshot failed: {e}")
        return False


def goto(page, url, preloader=False):
    try:
        r = page.goto(url, wait_until="domcontentloaded", timeout=45000)
    except Exception as e:
        log(f"   goto failed {url}: {e}")
        return None
    settle(page, preloader)
    return r


# ----------------------------------------------------------------- about page
def find_about(links, home):
    best, best_score = None, 0
    for l in links:
        u = norm(l["href"])
        if u == norm(home) or SKIP_EXT.search(urlparse(u).path) or DANGEROUS.search(u):
            continue
        t, path = l["text"].lower(), urlparse(u).path.lower()
        last = re.sub(r"\.(php|html?)$", "", path.rstrip("/").rsplit("/", 1)[-1])
        s = 0
        if re.fullmatch(r"about( us)?|about [a-z]+", t) and len(t.split()) <= 2: s = 100
        if re.fullmatch(r"about(-us|_us|us)?", last): s = max(s, 95)
        if "about" in t: s = max(s, 70)
        if "about" in path: s = max(s, 60)
        if re.search(r"who we are|our story|our company|company|mission|who-we-are|our-story", t + path): s = max(s, 40)
        if not s:
            continue
        if l["nav"]: s += 5
        s -= 2 * max(0, path.strip("/").count("/") - 1)  # prefer top-level over about/team/xyz
        if s > best_score:
            best, best_score = u, s
    return best


# ----------------------------------------------------------------- crawling
def score_link(l, depth, base, scope_dirs):
    u = l["href"]
    p = urlparse(u)
    s = depth * 10 + max(0, p.path.strip("/").count("/")) * 4
    if l["nav"]: s -= 12
    if p.query: s += 15
    if re.search(r"(about|service|product|contact|pricing|portfolio|work|project|team|faq|blog|news|program|how-it-works|insights|gallery|shop)", u + l["text"], re.I):
        s -= 6
    return s


def crawl(ctx, start_pages, scope, lo, hi, out_dir, base, exclude=None, is_dash=False, seed_links=None, label="site"):
    """Visit & screenshot pages in scope, most-relevant first, until hi pages or none left."""
    page = ctx.new_page()
    seen, shots, variants = set(), [], {}
    counter = itertools.count()
    heap = []

    def push(l, depth, force=None):
        u = norm(l["href"])
        if u in seen or not in_scope(u, scope) or DANGEROUS.search(u) or SKIP_EXT.search(urlparse(u).path):
            return
        if LOGINISH.search(u):
            return
        if exclude and exclude(u):
            return
        # limit near-duplicate templates (news-details.php?id=1..99): max 2 per path
        key = urlparse(u).path
        if urlparse(u).query and variants.get(key, 0) >= 2:
            return
        seen.add(u)
        raw = l["href"].split("#")[0]
        heapq.heappush(heap, (force if force is not None else score_link(l, depth, base, None), next(counter), raw, depth))

    for i, u in enumerate(start_pages):  # first start page (home / dashboard landing) is always shot first
        push({"href": u, "text": "", "nav": True}, 0, force=-100 + i)
    for l in (seed_links or []):
        push(l, 1)

    n = 0
    while heap and n < hi:
        _, _, u, depth = heapq.heappop(heap)
        resp = goto(page, u, preloader=(n == 0 and not is_dash))
        if resp is None or resp.status >= 400:
            log(f"   skip {u} (status {resp.status if resp else 'n/a'})")
            continue
        seen.add(norm(page.url))
        final = norm(page.url)
        if not in_scope(final, scope) or (exclude and exclude(final)):
            log(f"   skip {u} (redirected out of scope -> {final})")
            continue
        if is_dash and page.query_selector("input[type=password]"):
            log(f"   skip {u} (bounced to login - session lost?)")
            continue
        q = urlparse(u).query
        if q:
            variants[urlparse(u).path] = variants.get(urlparse(u).path, 0) + 1
        n += 1
        fn = f"{out_dir}/{n:02d}_{slug(u, base)}.png"
        if shoot(page, fn):
            shots.append(u)
            log(f"  [{label} {n:02d}] {u}")
        for l in get_links(page):
            push(l, depth + 1)
    page.close()
    if len(shots) < min(lo, hi):
        log(f"  NOTE: only {len(shots)} {label} pages exist/were reachable (target {lo}-{hi}) - that is every page found.")
    return shots


def sitemap_links(ctx, origin, scope):
    out = []
    for path in ("/sitemap.xml", urlparse(scope).path.rstrip("/") + "/sitemap.xml"):
        try:
            r = ctx.request.get(origin + path, timeout=10000)
            if r.ok:
                for m in re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", r.text()):
                    if m.endswith(".xml"):
                        continue
                    out.append({"href": m, "text": "", "nav": False})
        except Exception:
            pass
    return out


# ----------------------------------------------------------------- video
def record_video(browser, name, steps, storage_state=None):
    """steps(page) performs navigation + scrolling while recording."""
    vdir = f"vid_{name}"
    shutil.rmtree(vdir, ignore_errors=True)
    kw = dict(viewport={"width": W, "height": H}, record_video_dir=vdir,
              record_video_size={"width": W, "height": H}, user_agent=UA,
              is_mobile=MOBILE, has_touch=MOBILE, locale="en-NG")
    if storage_state:
        kw["storage_state"] = storage_state
    ctx = browser.new_context(**kw)
    page = ctx.new_page()
    try:
        steps(page)
    except Exception as e:
        log(f"   video '{name}' error: {e}")
    ctx.close()
    src = glob.glob(f"{vdir}/*.webm")
    if not src:
        log(f"   video '{name}': no recording produced")
        return
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", "0.5", "-i", src[0], "-c:v", "libx264",
                    "-pix_fmt", "yuv420p", "-crf", "20", "-r", "30", "-movflags", "+faststart",
                    f"{VID_DIR}/{name}.mp4"], check=True)
    log(f"  video saved: videos/{name}.mp4")


def scroll_page(page, url=None, preloader=False, max_secs=44, min_secs=12, hold=3000):
    if url:
        page.goto(url, wait_until="domcontentloaded", timeout=60000)
    settle(page, preloader)
    height = page.evaluate("document.documentElement.scrollHeight")
    secs = min(max(height / 250, min_secs), max_secs)
    page.evaluate(SCROLL_JS, int(secs * 1000))
    try:
        page.wait_for_load_state("networkidle", timeout=5000)
    except Exception:
        pass
    page.wait_for_timeout(hold)


# ----------------------------------------------------------------- dashboard
DASH_CANDIDATES = ["dashboard/", "dashboard/auth/login.php", "admin/", "admin/login.php", "backend/",
                   "backend/login.php", "portal/login.php", "login", "login.php", "app/dashboard/"]


def probe_login(ctx, base, explicit, home_links):
    """Return the URL of a page with a password field, or None."""
    cands = []
    if explicit:
        cands.append(explicit)
    root = dir_of(base)
    # links on the home page that look like admin/dashboard entry points
    for l in home_links:
        if re.search(r"(dashboard|admin|backend|login|sign-?in|staff|portal)", l["href"] + " " + l["text"], re.I):
            if urlparse(l["href"]).netloc == urlparse(base).netloc and not DANGEROUS.search(l["href"]):
                cands.append(l["href"])
    cands += [urljoin(root, c) for c in DASH_CANDIDATES]
    # also try one level up (index nested in a subfolder, dashboard beside it or above it)
    parent = urljoin(root, "../")
    cands += [urljoin(parent, c) for c in DASH_CANDIDATES[:4]]
    page = ctx.new_page()
    tried = set()
    for c in cands:
        if c in tried:
            continue
        tried.add(c)
        r = goto(page, c)
        if r is None or r.status >= 400:
            continue
        if page.query_selector("input[type=password]"):
            found = page.url
            page.close()
            return found
        # not a login page itself; maybe it links to one
        for l in get_links(page):
            if re.search(r"(login|sign-?in)", l["href"], re.I) and not DANGEROUS.search(l["href"]) \
                    and urlparse(l["href"]).netloc == urlparse(base).netloc and l["href"] not in tried:
                tried.add(l["href"])
                r2 = goto(page, l["href"])
                if r2 and r2.status < 400 and page.query_selector("input[type=password]"):
                    found = page.url
                    page.close()
                    return found
    page.close()
    return None


def dashboard_root(login_url):
    d = dir_of(login_url)
    parts = d.rstrip("/").rsplit("/", 1)
    if parts[-1].lower() in ("auth", "login", "account", "accounts", "user"):
        d = parts[0] + "/"
    return d


def do_login(page, login_url, user, pw):
    goto(page, login_url)
    pwf = page.query_selector("input[type=password]")
    if not pwf:
        return False, "no password field on login page"
    # username = last visible text-ish input that comes before the password field in DOM
    handle = page.evaluate_handle("""() => {
      const pw = document.querySelector('input[type=password]');
      const form = pw.form || document;
      const ins = [...form.querySelectorAll('input')].filter(i =>
        ['text','email','tel',''].includes((i.type||'').toLowerCase()) && i.offsetParent !== null);
      const before = ins.filter(i => i.compareDocumentPosition(pw) & Node.DOCUMENT_POSITION_FOLLOWING);
      return (before.pop() || ins[0]) || null;
    }""").as_element()
    if handle:
        handle.fill(user)
    else:
        log("   (no username field found - filling password only)")
    pwf.fill(pw)
    submit = page.query_selector("form:has(input[type=password]) [type=submit], form:has(input[type=password]) button")
    try:
        with page.expect_navigation(wait_until="domcontentloaded", timeout=20000):
            (submit.click() if submit else pwf.press("Enter"))
    except Exception:
        pass
    settle(page)
    if page.query_selector("input[type=password]"):
        txt = (page.inner_text("body") or "")[:200].replace("\n", " ")
        if re.search(r"(2fa|two-factor|verification code|one-time|otp)", page.url + txt, re.I):
            return False, "login needs a 2FA/OTP code (not supported - disable 2FA for the capture account)"
        return False, f"still on login page after submit: {txt!r}"
    return True, page.url


# ================================================================= main
def main():
    base = URL
    base_dir = dir_of(base)
    origin = f"{urlparse(base).scheme}://{urlparse(base).netloc}"
    log(f"Index URL : {base}\nScope     : {base_dir}\nMode      : {'mobile' if MOBILE else 'desktop'}")

    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--disable-blink-features=AutomationControlled"])
        mk = lambda **k: browser.new_context(viewport={"width": W, "height": H}, user_agent=UA,
                                             is_mobile=MOBILE, has_touch=MOBILE, locale="en-NG", **k)
        ctx = mk()

        # ---- 1. home page: links + about page + dashboard detection
        p = ctx.new_page()
        r = goto(p, base, preloader=True)
        if r is None or r.status >= 400:
            sys.exit(f"Cannot open index URL (status {r.status if r else 'n/a'})")
        home_final = p.url
        home_links = get_links(p)
        p.close()

        about_url = find_about(home_links, base)
        log(f"Main about page: {about_url or 'NOT FOUND in menu'}")

        login_url = probe_login(ctx, base, DASH_URL, home_links)
        dash_scope = dashboard_root(login_url) if login_url else None
        log(f"Dashboard login: {login_url or 'NOT FOUND'}" + (f"  (scope {dash_scope})" if dash_scope else ""))

        def is_admin_area(u):
            if dash_scope and in_scope(u, dash_scope):
                return True
            segs = set(urlparse(u).path.lower().strip("/").split("/"))
            return bool(segs & ADMIN_SEGS)

        # ---- 2. videos: home + about
        record_video(browser, "home", lambda pg: scroll_page(pg, home_final, preloader=True))
        if about_url:
            record_video(browser, "about", lambda pg: scroll_page(pg, about_url))
        else:
            log("  about video skipped (no about page found)")

        # ---- 3. public-site screenshots (30-50, every page if fewer)
        log("\nPublic site screenshots:")
        extra = sitemap_links(ctx, origin, base_dir)
        starts = [home_final] + ([about_url] if about_url else [])
        crawl(ctx, starts, base_dir, SITE_MIN, SITE_MAX, SS_SITE, base_dir,
              exclude=is_admin_area, seed_links=home_links + extra, label="site")

        # ---- 4. dashboard
        if login_url and DASH_USER and DASH_PASS:
            log("\nDashboard login:")
            dctx = mk()
            lp = dctx.new_page()
            ok, info = do_login(lp, login_url, DASH_USER, DASH_PASS)
            if ok:
                log(f"  logged in -> {info}")
                state = "dash_state.json"
                dctx.storage_state(path=state)
                landing_links = get_links(lp)
                landing = lp.url
                lp.close()
                shots = crawl(dctx, [landing], dash_scope, 1, DASH_MAX, SS_DASH, dash_scope,
                              is_dash=True, seed_links=landing_links, label="dash")
                tour = shots[1:6]  # a few more pages after the home view

                def dash_steps(pg):
                    scroll_page(pg, landing, max_secs=18, min_secs=8, hold=1500)
                    for t in tour:
                        scroll_page(pg, t, max_secs=7, min_secs=4, hold=800)
                record_video(browser, "dashboard", dash_steps, storage_state=state)
            else:
                log(f"  LOGIN FAILED: {info}")
            dctx.close()
        elif login_url:
            log("\nDashboard found but no DASH_USER/DASH_PASS supplied - dashboard skipped.")
        else:
            log("\nNo dashboard found. Pass dashboard_url to point at it directly.")

        ctx.close()
        browser.close()

    # ---- 5. zip
    with open(f"{OUT}/report.txt", "w") as f:
        f.write("\n".join(REPORT).replace(DASH_PASS, "***") if DASH_PASS else "\n".join(REPORT))
    with zipfile.ZipFile("site2mp4-results.zip", "w", zipfile.ZIP_DEFLATED) as z:
        for root, _, files in os.walk(OUT):
            for fn in files:
                full = os.path.join(root, fn)
                z.write(full, os.path.relpath(full, OUT))
    log("\nWrote site2mp4-results.zip")


if __name__ == "__main__":
    main()
