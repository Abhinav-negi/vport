<p align="center"><img src="icon.svg" width="96" alt=""></p>

<h1 align="center">vport</h1>

<p align="center">A small harbor for your laptop: see every open port, and start any of your projects in one click.</p>

![vport at night: running projects are lit ships in the harbor, with their port numbers on the hull](docs/night.png)

Ever wondered *what is running on port 3000?*, or which terminal your project is in, or why `npm run dev` says the port is taken?
vport answers that at a glance. It finds the projects on your laptop by itself, runs them with one click, and shows every open port with the program and project behind it.

## What it does

- **Projects.** vport searches your home folder for projects and lists them, recent ones first. Older ones fold into an *Older projects* section. A project with several parts (a `client`, a `server`…) shows as one group.
- **Sections.** Sort projects your way: ⋯ → *Move to* → *New section…* (say *Working on* or *College*). Each section is a fold you open with one click. Projects on Vercel, Netlify, Firebase and similar hosts are spotted by themselves and fold into *Hosted*. Anything running always stays in view.
- **One click to run.** **Start** runs the project's own dev command. When there is more than one, pick it in the ⋯ menu under *Run with*. vport remembers your pick, and also learns the command you used if you started the project from a terminal. A project that was never installed gets **Install & start**.
- **Ports.** Every open port, what is on it, which project it belongs to, and who can open it: *only this laptop*, *Tailscale*, or *the whole network* (shown in red, so you notice).
- **Stop** anything of yours that is holding a port. System programs are never offered a Stop button.
- **Always use one port.** Pin a project to a port so your links and bookmarks keep working.
- **A sky that follows your clock.** Dawn, day, dusk and night. You can also pick one with the sun/moon button.

![vport by day](docs/day.png)

## How it finds the right command

vport reads what each project already says about itself. It never guesses with AI, and it never runs anything it didn't find.

| The project has | vport runs |
|---|---|
| `package.json` scripts `dev`, `start`, `serve` or `preview` | that script, with npm, pnpm, yarn or bun (picked from the lock file) |
| `compose.yaml` / `docker-compose.yml` | `docker compose up` |
| `manage.py` | `python3 manage.py runserver` |

When there are several, it starts with the one your README recommends, then `dev`, then `start`.

A port belongs to a project when a node, bun, deno or python program is listening from inside that project's folder. That is how vport recognises projects you started yourself, outside vport.

## Install

Linux only for now. You need:

- **Python 3.8 or newer.** vport uses nothing outside the standard library.
- **`ss`** (part of `iproute2`, already on most Linux systems).
- **A Chromium-family browser** (Brave, Chromium, Chrome, Edge or Vivaldi) to give vport its own window. Without one, vport opens in your default browser.
- **`zenity`** (optional), for the folder picker behind *Add folder*.

```bash
git clone https://github.com/Abhinav-negi/vport.git
cd vport
python3 vport.py --install
```

Then open **vport** from your apps menu. Or run `python3 vport.py` from the folder.

- **Quit vport** (top right) closes vport. Projects you started keep running, and opening vport again shows them.
- To remove it from your apps menu: `python3 vport.py --uninstall`. Your settings live in `~/.config/vport`; delete that folder to remove them too.

## Privacy and safety

- vport runs at `http://127.0.0.1:7073`, so only your own laptop can reach it. Nothing is sent anywhere, and the page loads nothing from the internet.
- Every action needs a secret key that vport makes fresh each time it starts and keeps in memory. Its own window receives the key through a one-time ticket that works once, within a minute. Other websites, and other programs on your laptop, can't drive vport.
- Stop only ever acts on programs that you own. It never touches system programs or vport itself, and it asks before it stops anything.
- The project search reads folder names and a few small files (`package.json`, lock files, your README). It skips hidden folders, `node_modules` and build folders.

## For developers

Two files do everything: `vport.py` (the small local server) and `index.html` (the whole interface).

- `python3 vport.py --selftest` checks the port parsing, command detection, project search and the safety checks.
- Open `http://127.0.0.1:7073/#demo` to see a sample harbor with made-up projects (it's what the screenshots use).

## License

[MIT](LICENSE). The display font, [Big Shoulders](https://github.com/xotypeco/big_shoulders), is under the SIL Open Font License ([fonts/OFL.txt](fonts/OFL.txt)).
