#!/usr/bin/env python3
"""vport: see every open port on this laptop and start your projects in one click.
Run: python3 vport.py  (opens its window; http://127.0.0.1:7073, only this laptop can reach it).
Add to / remove from your apps menu: python3 vport.py --install | --uninstall
Check: python3 vport.py --selftest"""
import hmac, json, os, re, secrets, shlex, shutil, signal, subprocess, sys, threading, time
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

VERSION = "1.0.0"
PORT = int(os.environ.get("VPORT_PORT", 7073))
HERE = os.path.dirname(os.path.abspath(__file__))
HOME = os.path.expanduser("~")
CONF = os.path.join(HOME, ".config", "vport")
LOGS = os.path.join(CONF, "logs")
SAVED = os.path.join(CONF, "projects.json")
TICKET_FILE = os.path.join(CONF, f"ticket-{PORT}")
TOKEN = None  # random key made at each start, kept only in memory; vport's own window gets it via a one-time ticket
# Folders the laptop search never enters: installed packages, build output, caches, system leftovers.
PRUNE = {"node_modules", "dist", "build", "out", "vendor", "venv", "env", "__pycache__", "target", "coverage",
         "site-packages", "snap", "go", "Trash"}
DEPTH = 7
OLDER_DAYS = 120
GENERIC = {"web", "app", "client", "server", "frontend", "backend", "api", "site", "www", "ui", "src"}
JS_TOOLS = (("pnpm-lock.yaml", "pnpm"), ("yarn.lock", "yarn"), ("bun.lockb", "bun"), ("bun.lock", "bun"))
SCRIPTS = ("dev", "start", "serve", "preview")  # npm scripts that start something, best first
ALLOWED_HOSTS = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}
STATIC = {"/icon.svg": ("icon.svg", "image/svg+xml"),
          "/fonts/BigShouldersDisplay.ttf": ("fonts/BigShouldersDisplay.ttf", "font/ttf")}  # fixed list: nothing else is served
APP_BROWSERS = ("brave-browser", "brave-browser-stable", "chromium", "chromium-browser", "google-chrome",
                "google-chrome-stable", "microsoft-edge", "microsoft-edge-stable", "vivaldi-stable")
DESKTOP_FILE = os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.join(HOME, ".local", "share"),
                            "applications", "vport.desktop")
ALLOWED_ORIGINS = {f"http://{h}" for h in ALLOWED_HOSTS}
WELL_KNOWN = {22: "SSH", 53: "DNS", 631: "Printing service", 3306: "MySQL", 5432: "PostgreSQL",
              6379: "Redis", 27017: "MongoDB", 5037: "Android bridge (adb)"}
RUNTIMES = {"node", "bun", "deno", "python3", "python"}  # what project commands start; other tools in a project folder don't count
REACH_RANK = {"local": 0, "tailscale": 1, "network": 2}
USERS = re.compile(r'\("([^"]+)",pid=(\d+)')
ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


# ---------- ports ----------

def reach(addr):
    """Who can open a port, from the address it listens on."""
    if "tailscale" in addr:
        return "tailscale"
    a = addr.split("%")[0].strip("[]")
    return "local" if a.startswith("127.") or a == "::1" else "network"


def parse_ss(text):
    """Rows from `ss -ltnpH`: one per (port, program), keeping the widest reach."""
    rows = {}
    for line in text.splitlines():
        f = line.split()
        if len(f) < 4:
            continue
        local = f[3]
        addr, _, port = local.rpartition(":")
        if not port.isdigit():
            continue
        m = USERS.search(line)
        prog, pid = (m[1], int(m[2])) if m else (None, None)
        key = (int(port), pid)
        r = reach(addr)
        if key not in rows or REACH_RANK[r] > REACH_RANK[rows[key]["reach"]]:
            rows[key] = {"port": int(port), "proto": "tcp", "reach": r, "pid": pid, "program": prog}
    return sorted(rows.values(), key=lambda r: r["port"])


def proc(pid, what):
    try:
        if what in ("cwd", "exe"):
            return os.readlink(f"/proc/{pid}/{what}")
        with open(f"/proc/{pid}/cmdline", "rb") as fh:
            return [a.decode(errors="replace") for a in fh.read().split(b"\0") if a]
    except OSError:
        return None


def is_runtime(pid):
    return os.path.basename(proc(pid, "exe") or "").split(" ")[0] in RUNTIMES


def mine(pid):
    try:
        return os.stat(f"/proc/{pid}").st_uid == os.getuid()
    except OSError:
        return False


def short_cmd(args):
    # "/home/x/.nvm/.../node /home/x/app/node_modules/.bin/vite --host" -> "node vite --host"
    return " ".join(os.path.basename(a) if a.startswith("/") else a for a in (args or [])[:8])[:120]


def listening():
    out = subprocess.run(["ss", "-ltnpH"], capture_output=True, text=True, timeout=5).stdout
    return parse_ss(out)


# ---------- settings ----------

LOCK = threading.Lock()
DEFAULTS = {"roots": [HOME], "extra": [], "hidden": [], "ports": {}, "commands": {}, "learned": {}, "found": [], "new": [], "sections": {}}


def load_saved():
    try:
        with open(SAVED) as fh:
            d = json.load(fh)
    except (OSError, ValueError):
        d = {}
    return {k: type(v)(d.get(k, v)) for k, v in DEFAULTS.items()}


def save(d):
    os.makedirs(CONF, exist_ok=True)
    tmp = SAVED + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(d, fh, indent=2)
    os.replace(tmp, SAVED)


def update(fn):
    """Read, change and write the settings file as one step."""
    with LOCK:
        d = load_saved()
        fn(d)
        save(d)
        return d


# ---------- what to run ----------

def read_json(path):
    try:
        with open(path) as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def js_tool(path):
    """npm, pnpm, yarn or bun, from the lock file here or in a parent folder (monorepos keep it at the top)."""
    d = path
    for _ in range(4):
        for lock, tool in JS_TOOLS:
            if os.path.exists(os.path.join(d, lock)):
                return tool
        if os.path.exists(os.path.join(d, "package-lock.json")) or d == HOME:
            break
        d = os.path.dirname(d)
    return "npm"


def run_words(tool, name):
    if tool == "npm":
        return ["npm", "start"] if name == "start" else ["npm", "run", name]
    return [tool, "run", name] if tool == "bun" else [tool, name]


def readme_commands(path):
    """Command lines in the README's code blocks, used only to break ties between options."""
    for n in ("README.md", "readme.md", "README.MD", "README"):
        try:
            with open(os.path.join(path, n), errors="replace") as fh:
                text = fh.read(200_000)
        except OSError:
            continue
        return {re.sub(r"\s+", " ", m).strip() for m in re.findall(r"^\s*\$?\s*((?:npm|pnpm|yarn|bun|docker compose|python3? manage\.py)\b[^\n&|;#]*)", text, re.M)}
    return set()


def commands(path):
    """Ways to start the project in `path`, best guess first: [{"label": "npm run dev", "argv": [...]}]."""
    out = []
    scripts = read_json(os.path.join(path, "package.json")).get("scripts")
    if isinstance(scripts, dict):
        tool = js_tool(path)
        for name in [n for n in SCRIPTS if n in scripts]:
            argv = run_words(tool, name)
            out.append({"label": " ".join(argv), "argv": argv, "js": True})
    if any(os.path.exists(os.path.join(path, f)) for f in ("compose.yaml", "compose.yml", "docker-compose.yml", "docker-compose.yaml")):
        out.append({"label": "docker compose up", "argv": ["docker", "compose", "up"]})
    if os.path.exists(os.path.join(path, "manage.py")):
        out.append({"label": "python3 manage.py runserver", "argv": ["python3", "manage.py", "runserver"]})
    if len(out) > 1:  # README tie-breaker: options it mentions move up, otherwise the order above stays
        said = readme_commands(path)
        out.sort(key=lambda c: c["label"] not in said)
    return out


def needs_install(path, cmd):
    if not cmd.get("js"):
        return False
    d = path
    for _ in range(4):  # monorepos often install into the top folder only
        if os.path.isdir(os.path.join(d, "node_modules")):
            return False
        if d == HOME:
            break
        d = os.path.dirname(d)
    return True


def chosen(p, saved):
    """Your pick, else what you last ran in a terminal, else the best guess."""
    labels = [c["label"] for c in p["commands"]]
    for pick in (saved["commands"].get(p["id"]), saved["learned"].get(p["id"])):
        if pick in labels:
            return p["commands"][labels.index(pick)]
    return p["commands"][0]


# ---------- the laptop search ----------

# Files a hosting service leaves in a project: such a project is "Hosted" and folds away by default.
HOSTED = ("vercel.json", ".vercel", "netlify.toml", ".netlify", "firebase.json", ".firebaserc", "fly.toml",
          "wrangler.toml", "wrangler.json", "wrangler.jsonc", "render.yaml", "railway.json", "railway.toml", "app.yaml")
PIER = "@pier"  # a section value meaning "keep it on the main list", even if it's hosted or older
MARKERS = {"package.json", "manage.py", "compose.yaml", "compose.yml", "docker-compose.yml", "docker-compose.yaml"}
SCAN = {"running": False, "seen": 0}


def walk(root, depth=DEPTH):
    """Every folder under root that has something to start. Skips hidden folders and PRUNE."""
    found, stack = [], [(root, 0)]
    while stack:
        d, level = stack.pop()
        try:
            entries = list(os.scandir(d))
        except OSError:
            continue
        SCAN["seen"] += 1
        if d != HOME and MARKERS & {e.name for e in entries} and commands(d):
            found.append(d)
        if level < depth:
            stack += [(e.path, level + 1) for e in entries
                      if not e.name.startswith(".") and e.name not in PRUNE and e.is_dir(follow_symlinks=False)]
    return sorted(found, key=str.lower)


def rescan():
    if SCAN["running"]:
        return
    SCAN.update(running=True, seen=0)
    try:
        roots = load_saved()["roots"]
        found = sorted({p for r in roots if os.path.isdir(r) for p in walk(r)}, key=str.lower)

        def store(d):
            before = set(d["found"])
            d["new"] = [p for p in found if before and p not in before]
            d["found"] = found
        update(store)
    finally:
        SCAN["running"] = False


def last_active(path):
    """When someone last worked here: the last git commit/checkout if there is git, else the project file's date.
    Folder dates are useless for this: copying a disk to a new laptop resets them, and `git status` touches .git/index."""
    try:
        with open(os.path.join(path, ".git", "logs", "HEAD"), "rb") as fh:
            fh.seek(max(0, os.fstat(fh.fileno()).st_size - 4096))
            last = fh.read().splitlines()[-1].decode(errors="replace")
        return int(last.split("\t")[0].split()[-2])
    except (OSError, IndexError, ValueError):
        pass
    times = []
    for f in MARKERS:
        try:
            times.append(os.stat(os.path.join(path, f)).st_mtime)
        except OSError:
            pass
    return max(times, default=0)


def project_id(path):
    return re.sub(r"[^a-z0-9]+", "-", os.path.relpath(path, HOME).lower()).strip("-")


def display_name(path):
    base = os.path.basename(path)
    return f"{os.path.basename(os.path.dirname(path))} / {base}" if base.lower() in GENERIC else base


def projects(saved=None):
    saved = saved or load_saved()
    paths = sorted(set(saved["found"]) | {p for p in saved["extra"] if os.path.isdir(p)}, key=str.lower)
    out = {}
    for path in paths:
        cmds = commands(path)
        pid = project_id(path)
        if not cmds:
            continue
        # A project inside another found project is one of its parts (monorepos: client, server, …).
        parent = next((project_id(q) for q in sorted(paths, key=len, reverse=True)
                       if path.startswith(q + os.sep)), None)
        out[pid] = {"id": pid, "name": display_name(path), "path": path, "parent": parent,
                    "commands": cmds, "fixedPort": saved["ports"].get(pid), "new": path in saved["new"],
                    "hidden": pid in saved["hidden"], "section": saved["sections"].get(pid),
                    "hosted": any(os.path.exists(os.path.join(path, m)) for m in HOSTED)}
    for p in out.values():
        if p["parent"] not in out:
            p["parent"] = None
    return out


def owner(cwd, projs):
    """The project whose folder holds cwd (deepest match wins)."""
    best = None
    for p in projs.values():
        if cwd and (cwd == p["path"] or cwd.startswith(p["path"] + os.sep)):
            if not best or len(p["path"]) > len(best["path"]):
                best = p
    return best


def pidfile(pid_):
    return os.path.join(LOGS, pid_ + ".pid")


def started_group(p):
    """Process group vport started for this project, if it is still alive and still in that folder."""
    try:
        with open(pidfile(p["id"])) as fh:
            g = int(fh.read())
        os.killpg(g, 0)
    except (OSError, ValueError):
        return None
    return g if proc(g, "cwd") == p["path"] else None


# ---------- state ----------

def parent_pid(pid):
    try:
        with open(f"/proc/{pid}/stat") as fh:
            return int(fh.read().rsplit(")", 1)[1].split()[1])
    except (OSError, ValueError, IndexError):
        return 0


def learned_command(pid, p):
    """If you started this project from a terminal: which of its commands did it (looked up in the parents)."""
    for _ in range(4):
        pid = parent_pid(pid)
        if pid <= 1:
            return None
        words = [os.path.basename(w) for w in proc(pid, "cmdline") or []]
        for c in p["commands"]:
            n = len(c["argv"])
            if any(words[i:i + n] == c["argv"] for i in range(len(words))):
                return c["label"]
    return None


def state():
    saved = load_saved()
    projs = projects(saved)
    ports, learned = [], {}
    for r in listening():
        pid = r["pid"]
        row = {"port": r["port"], "proto": r["proto"], "reach": r["reach"], "mine": False, "self": False,
               "program": r["program"] or WELL_KNOWN.get(r["port"], "Hidden"), "cmd": "", "project": None}
        if pid:
            row["mine"] = mine(pid)
            row["self"] = pid == os.getpid()
            row["cmd"] = short_cmd(proc(pid, "cmdline"))
            rt = is_runtime(pid)
            if rt:  # node names its main thread "MainThread"; show the runtime instead
                row["program"] = os.path.basename(proc(pid, "exe")).split(" ")[0]
            p = owner(proc(pid, "cwd"), projs) if rt else None
            if row["self"]:
                row["program"], row["project"] = "vport", "vport"
            elif p:
                row["project"] = p["name"]
                if not started_group(p) and p["id"] not in saved["learned"]:
                    seen = learned_command(pid, p)
                    if seen:
                        learned[p["id"]] = seen
            row["projectId"] = p["id"] if p and not row["self"] else None
        ports.append(row)
    if learned:
        saved = update(lambda d: d["learned"].update(learned))
    now, out = time.time(), []
    for p in projs.values():
        live = sorted({o["port"] for o in ports if o.get("projectId") == p["id"]})
        cmd = chosen(p, saved)
        active = last_active(p["path"])
        out.append({"id": p["id"], "name": p["name"], "path": p["path"].replace(HOME, "~", 1), "parent": p["parent"],
                    "ports": live, "running": bool(live) or started_group(p) is not None,
                    "commands": [c["label"] for c in p["commands"]], "command": cmd["label"],
                    "needsInstall": needs_install(p["path"], cmd), "fixedPort": p["fixedPort"], "new": p["new"], "hidden": p["hidden"],
                    "section": p["section"], "hosted": p["hosted"],
                    "older": now - active > OLDER_DAYS * 86400, "lastActive": int(active)})
    out.sort(key=lambda p: (not p["running"], -p["lastActive"]))
    return {"projects": out, "ports": ports, "search": {"running": SCAN["running"], "seen": SCAN["seen"]}}


# ---------- actions ----------

def tool_path():
    """PATH with the folder of the npm your terminal uses first. Menu launches skip .bashrc (where nvm
    sets PATH) and would otherwise pick an older system npm/node, so ask your login shell once."""
    shell = os.environ.get("SHELL") or "/bin/bash"
    try:
        out = subprocess.run([shell, "-ic", "command -v npm"], capture_output=True, text=True,
                             timeout=10, stdin=subprocess.DEVNULL).stdout
        npm = next((l.strip() for l in reversed(out.splitlines()) if l.strip().endswith("/npm")), None)
    except (subprocess.TimeoutExpired, OSError):
        npm = None
    path = os.environ.get("PATH", "")
    return os.path.dirname(npm) + os.pathsep + path if npm else path


PATH = None


def start(p):
    global PATH
    if started_group(p):
        return 200, "Already running."
    PATH = PATH or tool_path()
    cmd = chosen(p, load_saved())
    argv = list(cmd["argv"])
    if not shutil.which(argv[0], path=PATH):
        return 500, f"Can't find {argv[0]} on this laptop."
    env = dict(os.environ, PATH=PATH, BROWSER="none", FORCE_COLOR="0", NO_COLOR="1")
    if p.get("fixedPort"):
        env["PORT"] = str(p["fixedPort"])
        if cmd.get("js"):
            argv += (["--"] if argv[0] == "npm" else []) + ["--port", str(p["fixedPort"])]
    line = shlex.join(argv)
    if needs_install(p["path"], cmd):  # first run: install the project's packages, then start it
        line = f"{shlex.quote(argv[0])} install && exec {line}"
    os.makedirs(LOGS, exist_ok=True)
    with open(os.path.join(LOGS, p["id"] + ".log"), "w") as log:
        log.write(f"$ {line}\n\n")
        log.flush()
        # Own session: keeps running when vport closes, and Stop can end the whole group.
        child = subprocess.Popen(["sh", "-c", line], cwd=p["path"], env=env, stdout=log, stderr=subprocess.STDOUT,
                                 stdin=subprocess.DEVNULL, start_new_session=True)
    with open(pidfile(p["id"]), "w") as fh:
        fh.write(str(child.pid))
    return 200, f"Starting {p['name']}."


def wait_gone(alive, secs=3.0):
    end = time.time() + secs
    while time.time() < end and alive():
        time.sleep(0.1)
    return not alive()


def stop_pids(pids):
    pids = [x for x in pids if x != os.getpid() and mine(x)]
    for x in pids:
        try:
            os.kill(x, signal.SIGTERM)
        except OSError:
            pass
    if not wait_gone(lambda: any(os.path.exists(f"/proc/{x}") and mine(x) for x in pids)):
        for x in pids:
            try:
                os.kill(x, signal.SIGKILL)
            except OSError:
                pass
    return bool(pids)


def stop(p):
    g = started_group(p)
    if g:
        os.killpg(g, signal.SIGTERM)

        def alive():
            try:
                os.killpg(g, 0)
                return True
            except OSError:
                return False
        if not wait_gone(alive):
            os.killpg(g, signal.SIGKILL)
    # Also anything else listening from this project's folder (e.g. started in a terminal).
    projs = {p["id"]: p}
    stop_pids([r["pid"] for r in listening()
               if r["pid"] and is_runtime(r["pid"]) and owner(proc(r["pid"], "cwd"), projs)])
    try:
        os.remove(pidfile(p["id"]))
    except OSError:
        pass
    return 200, f"{p['name']} stopped."


def kill_port(port):
    # Re-read the ports now: only stop what is on this port right now, owned by this user, and not vport.
    pids = {r["pid"] for r in listening() if r["port"] == port and r["pid"]}
    pids = {x for x in pids if mine(x) and x != os.getpid()}
    if not pids:
        return 400, "Nothing of yours is on that port."
    stop_pids(pids)
    return 200, f"Port {port} is free."


def read_log(p):
    try:
        with open(os.path.join(LOGS, p["id"] + ".log"), errors="replace") as fh:
            return ANSI.sub("", "".join(fh.readlines()[-200:])) or "(empty so far)"
    except OSError:
        return "No log yet. Start the project once and its output shows up here."


def add_folder():
    try:
        r = subprocess.run(["zenity", "--file-selection", "--directory", "--title=Add a project folder"],
                           capture_output=True, text=True)
    except FileNotFoundError:
        return 500, "Folder picker (zenity) is not installed."
    path = r.stdout.strip()
    if r.returncode != 0 or not path:
        return 204, ""
    if commands(path):
        update(lambda d: d["extra"].append(path) if path not in d["extra"] else None)
        return 200, f"Added {os.path.basename(path)}."
    # Not a project itself: treat it as a place where projects live, and search it.
    update(lambda d: d["roots"].append(path) if path not in d["roots"] else None)
    threading.Thread(target=rescan, daemon=True).start()
    return 200, f"Searching {os.path.basename(path)} for projects."


def set_port(p, port):
    if port in (None, ""):
        update(lambda d: d["ports"].pop(p["id"], None))
    elif isinstance(port, int) and 0 < port < 65536:
        update(lambda d: d["ports"].__setitem__(p["id"], port))
    else:
        return 400, "Pick a port between 1 and 65535."
    return 200, "Saved."


def set_command(p, label):
    # Only a command vport itself found for this project can be picked: the page never sends a command to run.
    if label not in [c["label"] for c in p["commands"]]:
        return 400, "That isn't one of this project's commands."
    update(lambda d: d["commands"].__setitem__(p["id"], label))
    return 200, f"{p['name']} will run with {label}."


def set_section(p, name):
    """Sections are just a label saved in vport's settings; the project's folder is never touched."""
    if name in (None, ""):
        update(lambda d: d["sections"].pop(p["id"], None))
        return 200, f"vport decides where {p['name']} goes again."
    if not isinstance(name, str) or not 0 < len(name.strip()) <= 40 or any(ord(c) < 32 for c in name):
        return 400, "Pick a section name of up to 40 characters."
    name = name.strip()
    update(lambda d: d["sections"].__setitem__(p["id"], name))
    return 200, f"{p['name']} is on the main list." if name == PIER else f"Moved {p['name']} to {name}."


def hide(p, on=True):
    """Hidden projects fold into "Older projects" and stay there, even after a new search."""
    def change(d):
        d["hidden"] = [i for i in d["hidden"] if i != p["id"]] + ([p["id"]] if on else [])
    update(change)
    return 200, f"{p['name']} is hidden from the pier." if on else f"{p['name']} is back on the pier."


# ---------- server ----------

def allowed(method, host, origin, path="/", token=None):
    """Host check stops other websites (DNS rebinding); Origin check stops other pages from acting;
    the key stops other programs and other users of this laptop, who could fake the first two."""
    if host not in ALLOWED_HOSTS:
        return False
    if path.startswith("/api/") and path != "/api/session" and not (TOKEN and token and hmac.compare_digest(token, TOKEN)):
        return False
    return method == "GET" or origin in ALLOWED_ORIGINS


class H(BaseHTTPRequestHandler):
    def send(self, code, body, ctype="application/json"):
        data = body.encode() if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def guard(self):
        if allowed(self.command, self.headers.get("Host"), self.headers.get("Origin"),
                   urlparse(self.path).path, self.headers.get("X-Vport-Token")):
            return True
        self.send(403, json.dumps({"msg": "Not allowed."}))
        return False

    def do_GET(self):
        if not self.guard():
            return
        u = urlparse(self.path)
        if u.path == "/version":  # lets a newer vport spot an older one still running
            return self.send(200, json.dumps({"version": VERSION}))
        if u.path == "/":
            with open(os.path.join(HERE, "index.html"), "rb") as fh:
                return self.send(200, fh.read(), "text/html; charset=utf-8")
        if u.path in STATIC:
            name, ctype = STATIC[u.path]
            with open(os.path.join(HERE, name), "rb") as fh:
                return self.send(200, fh.read(), ctype)
        if u.path == "/api/state":
            return self.send(200, json.dumps(state()))
        if u.path == "/api/log":
            p = projects().get(parse_qs(u.query).get("id", [""])[0])
            return self.send(200 if p else 404, json.dumps({"text": read_log(p) if p else "Unknown project."}))
        self.send(404, json.dumps({"msg": "Not found."}))

    def do_POST(self):
        if not self.guard():
            return
        try:
            body = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 10_000)) or b"{}")
        except ValueError:
            return self.send(400, json.dumps({"msg": "Bad request."}))
        path = urlparse(self.path).path
        if path == "/api/session":
            key = redeem(body.get("ticket"))
            return self.send(200 if key else 403, json.dumps({"key": key} if key else {"msg": "Open vport from your apps menu."}))
        if path == "/api/kill":
            port = body.get("port")
            code, msg = kill_port(port) if isinstance(port, int) else (400, "Bad port.")
        elif path == "/api/open":
            port = body.get("port")
            if isinstance(port, int) and 0 < port < 65536:
                subprocess.Popen(["xdg-open", f"http://localhost:{port}/"], stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, start_new_session=True)
                code, msg = 200, ""
            else:
                code, msg = 400, "Bad port."
        elif path == "/api/add":
            code, msg = add_folder()
        elif path == "/api/search":
            threading.Thread(target=rescan, daemon=True).start()
            code, msg = 200, "Searching your laptop for projects."
        elif path == "/api/quit":
            threading.Thread(target=SERVER.shutdown, daemon=True).start()
            code, msg = 200, "vport is closing."
        else:
            p = projects().get(body.get("id"))
            if not p:
                code, msg = 404, "Unknown project."
            elif path == "/api/start":
                code, msg = start(p)
            elif path == "/api/stop":
                code, msg = stop(p)
            elif path == "/api/port":
                code, msg = set_port(p, body.get("port"))
            elif path == "/api/command":
                code, msg = set_command(p, body.get("command"))
            elif path == "/api/section":
                code, msg = set_section(p, body.get("section"))
            elif path == "/api/hide":
                code, msg = hide(p, body.get("hidden", True) is not False)
            else:
                code, msg = 404, "Not found."
        self.send(code, json.dumps({"msg": msg}))

    def log_message(self, format, *args):
        pass


def write_private(path, text):
    os.makedirs(CONF, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)  # readable by you only
    with os.fdopen(fd, "w") as fh:
        fh.write(text)


def redeem(ticket):
    """Trade the one-time ticket from the window's address for the key. Works once, within a minute.
    The ticket is visible in the browser's command line to other users; the key never is."""
    try:
        with open(TICKET_FILE) as fh:
            good = fh.read().strip()
        fresh = time.time() - os.stat(TICKET_FILE).st_mtime < 60
        os.remove(TICKET_FILE)
    except OSError:
        return None
    return TOKEN if fresh and isinstance(ticket, str) and hmac.compare_digest(ticket, good) else None


def open_window():
    ticket = secrets.token_urlsafe(16)
    write_private(TICKET_FILE, ticket)
    url = f"http://127.0.0.1:{PORT}/#n={ticket}"
    app = next(filter(None, map(shutil.which, APP_BROWSERS)), None)
    if app:
        # A Chromium-family browser with its own profile folder: a plain window with its own dock icon,
        # kept apart from your normal browsing.
        subprocess.Popen([app, f"--app={url}", "--class=vport", f"--user-data-dir={CONF}/window",
                          "--no-first-run", "--no-default-browser-check"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    else:
        import webbrowser
        webbrowser.open(url)


SERVER = None


def desktop_entry():
    q = lambda p: '"' + p.replace("\\", "\\\\").replace('"', '\\"') + '"'  # .desktop quoting
    return "\n".join(["[Desktop Entry]", "Type=Application", "Name=vport",
                      "Comment=See every open port and start your projects in one click",
                      f"Exec={shlex.quote(sys.executable)} {q(os.path.join(HERE, 'vport.py'))}",
                      f"Icon={os.path.join(HERE, 'icon.svg')}", "Terminal=false",
                      "Categories=Development;", "StartupWMClass=vport", ""])


def install(on):
    if on:
        os.makedirs(os.path.dirname(DESKTOP_FILE), exist_ok=True)
        with open(DESKTOP_FILE, "w") as fh:
            fh.write(desktop_entry())
        print(f"vport is in your apps menu ({DESKTOP_FILE}).")
    else:
        try:
            os.remove(DESKTOP_FILE)
        except FileNotFoundError:
            pass
        print("vport is out of your apps menu. Its settings stay in ~/.config/vport (delete that folder to remove them).")


def running_version():
    import urllib.request
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/version", timeout=2) as r:
            return json.load(r).get("version")
    except (OSError, ValueError):
        return None


def replace_old():
    """After an update, an older vport may still hold the port and can't serve the new page. Stop it so this
    one takes over. Only a vport.py run by this same user is ever stopped; projects run in their own groups."""
    if running_version() == VERSION:
        return False
    for r in listening():
        pid = r["pid"]
        if r["port"] == PORT and pid and mine(pid) and any(w.endswith("vport.py") for w in proc(pid, "cmdline") or []):
            os.kill(pid, signal.SIGTERM)
            for _ in range(30):
                time.sleep(0.1)
                if not os.path.exists(f"/proc/{pid}"):
                    return True
    return False


def main():
    global SERVER, TOKEN
    try:
        SERVER = ThreadingHTTPServer(("127.0.0.1", PORT), H)
    except OSError:
        if not replace_old():
            open_window()  # this same vport is already running (or something else holds the port): show its window
            return
        SERVER = ThreadingHTTPServer(("127.0.0.1", PORT), H)
    TOKEN = secrets.token_urlsafe(24)
    threading.Thread(target=rescan, daemon=True).start()  # refresh the project list in the background
    if "--no-window" not in sys.argv:
        open_window()
    SERVER.serve_forever()


# ---------- self-test ----------

SAMPLE = """\
LISTEN 0 512 127.0.0.1:33469 0.0.0.0:* users:(("claude",pid=268084,fd=34))
LISTEN 0 4096 127.0.0.1:631 0.0.0.0:*
LISTEN 0 511 127.0.0.1:4747 0.0.0.0:* users:(("MainThread",pid=285825,fd=22))
LISTEN 0 4096 100.64.0.7%tailscale0:46342 0.0.0.0:*
LISTEN 0 4096 [fd7a:115c:a1e0::7]%tailscale0:44843 [::]:*
LISTEN 0 4096 [::1]:631 [::]:*
LISTEN 0 511 *:5173 *:* users:(("node",pid=999,fd=20))
LISTEN 0 511 [::1]:5173 [::]:* users:(("node",pid=999,fd=21))
LISTEN 0 511 0.0.0.0:3000 0.0.0.0:* users:(("next-server",pid=1000,fd=20),("next-server",pid=1001,fd=20))
"""


def selftest():
    import tempfile
    rows = {r["port"]: r for r in parse_ss(SAMPLE)}
    assert sorted(rows) == [631, 3000, 4747, 5173, 33469, 44843, 46342], sorted(rows)
    assert rows[631]["pid"] is None and rows[631]["reach"] == "local"      # [::1] and 127.0.0.1 merged
    assert rows[46342]["reach"] == "tailscale" and rows[44843]["reach"] == "tailscale"
    assert rows[5173]["reach"] == "network" and rows[5173]["program"] == "node"  # widest reach wins
    assert rows[3000]["pid"] == 1000 and rows[33469]["reach"] == "local"
    assert short_cmd(["/a/.nvm/bin/node", "/a/app/node_modules/.bin/vite", "--host"]) == "node vite --host"

    global TOKEN
    TOKEN = "k" * 32
    assert allowed("GET", f"127.0.0.1:{PORT}", None)                                     # the page itself
    assert allowed("GET", f"127.0.0.1:{PORT}", None, "/api/state", TOKEN)
    assert not allowed("GET", f"127.0.0.1:{PORT}", None, "/api/state", None)            # no key, no data
    assert not allowed("POST", f"127.0.0.1:{PORT}", f"http://127.0.0.1:{PORT}", "/api/kill", "wrong")
    assert allowed("POST", f"localhost:{PORT}", f"http://localhost:{PORT}", "/api/kill", TOKEN)
    assert allowed("POST", f"127.0.0.1:{PORT}", f"http://127.0.0.1:{PORT}", "/api/session", None)  # the trade itself
    global TICKET_FILE
    keep, TICKET_FILE = TICKET_FILE, os.path.join(tempfile.mkdtemp(), "ticket")
    write_private(TICKET_FILE, "abc")
    assert redeem("wrong") is None and redeem("abc") is None                 # a wrong try burns the ticket
    write_private(TICKET_FILE, "abc")
    assert redeem("abc") == TOKEN and redeem("abc") is None                   # works once
    TICKET_FILE = keep
    assert not allowed("GET", "evil.com", None)                                # DNS-rebinding guard
    assert not allowed("POST", f"127.0.0.1:{PORT}", "https://evil.com")        # other sites can't act
    assert not allowed("POST", f"127.0.0.1:{PORT}", None)

    with tempfile.TemporaryDirectory() as t:
        def put(rel, name, data):
            os.makedirs(os.path.join(t, rel), exist_ok=True)
            with open(os.path.join(t, rel, name), "w") as fh:
                fh.write(data if isinstance(data, str) else json.dumps(data))
        J = lambda rel: os.path.join(t, rel)
        put("app", "package.json", {"scripts": {"start": "node s", "dev": "vite", "build": "x"}})
        put("app/node_modules/dep", "package.json", {"scripts": {"dev": "x"}})
        put("mono", "package.json", {"scripts": {"dev": "turbo dev"}})
        put("mono", "pnpm-lock.yaml", "")
        put("mono", "vercel.json", "{}")
        put("mono/apps/web", "package.json", {"scripts": {"dev": "next dev"}})
        put("lib", "package.json", {"scripts": {"build": "tsc"}})
        put("srv", "package.json", {"scripts": {"start": "node s.js", "dev": "nodemon"}})
        put("srv", "README.md", "## Run\n```\nnpm start\n```\n")
        put("dock", "docker-compose.yml", "services: {}")
        put("dj", "manage.py", "")
        put(".hidden", "package.json", {"scripts": {"dev": "x"}})
        put("build/x", "package.json", {"scripts": {"dev": "x"}})

        found = [os.path.relpath(p, t) for p in walk(t)]
        assert found == ["app", "dj", "dock", "mono", "mono/apps/web", "srv"], found
        L = lambda rel: [c["label"] for c in commands(J(rel))]
        assert L("app") == ["npm run dev", "npm start"]                         # dev first, build ignored
        assert L("mono/apps/web") == ["pnpm dev"]                               # lock file in the top folder
        assert L("srv") == ["npm start", "npm run dev"]                         # README breaks the tie
        assert L("dock") == ["docker compose up"] and L("dj") == ["python3 manage.py runserver"]
        assert L("lib") == []
        assert not needs_install(J("app"), commands(J("app"))[0])               # has node_modules
        assert needs_install(J("srv"), commands(J("srv"))[0])
        assert not needs_install(J("dock"), commands(J("dock"))[0])

        saved = {**DEFAULTS, "found": [J(r) for r in found]}
        projs = projects(saved)
        web = projs[project_id(J("mono/apps/web"))]
        assert web["parent"] == project_id(J("mono")) and web["name"] == "apps / web"
        assert projs[project_id(J("app"))]["parent"] is None
        app = projs[project_id(J("app"))]
        assert chosen(app, saved)["label"] == "npm run dev"
        assert chosen(app, {**saved, "learned": {app["id"]: "npm start"}})["label"] == "npm start"
        pick = {**saved, "commands": {app["id"]: "npm run dev"}, "learned": {app["id"]: "npm start"}}
        assert chosen(app, pick)["label"] == "npm run dev"                       # your pick beats learned
        assert chosen(app, {**saved, "commands": {app["id"]: "rm -rf /"}})["label"] == "npm run dev"
        assert project_id(J("lib")) not in projects({**saved, "found": saved["found"] + [J("lib")]})
        assert projects({**saved, "hidden": [app["id"]]})[app["id"]]["hidden"]  # kept, folded away
        assert projects(saved)[project_id(J("mono"))]["hosted"] and not app["hosted"]  # vercel.json = hosted
        assert projects({**saved, "sections": {app["id"]: "College"}})[app["id"]]["section"] == "College"

        both = {"a": {"id": "a", "path": J("app")}, "w": {"id": "w", "path": J("mono/apps/web")}}
        assert (owner(J("app/src"), both) or {}).get("id") == "a"
        assert owner(J("apple"), both) is None                                 # prefix isn't a match
    assert is_runtime(os.getpid()) is False
    assert project_id(os.path.join(HOME, "code/My App/web")) == "code-my-app-web"
    entry = desktop_entry()
    assert "Exec=" in entry and 'vport.py"' in entry and "StartupWMClass=vport" in entry
    print("selftest ok")


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        selftest()
    elif "--install" in sys.argv or "--uninstall" in sys.argv:
        install("--install" in sys.argv)
    else:
        main()
