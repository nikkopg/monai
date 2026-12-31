# monai

A personal finance app that keeps your spending and your investments in one place, with an assistant you can ask about your money in plain language. It runs on your own computer.

## Features

- **Your money and investments together.** Track bank accounts, cash, spending, income and investments across all your platforms, with net worth over time. Accounts can be in rupiah or US dollars, and every total is shown in rupiah.
- **An assistant that's honest and private.** Ask "How much did I spend on food last month?" or "Add a grocery expense for yesterday." It never makes up a number: every figure comes from a tested calculation. It never changes your data until you approve. It runs on your computer by default, so your data stays with you.
- **Add your own skills and tools.** Teach the assistant with instruction files, and connect outside tools it can use. You approve each tool use before it happens.
- **Use it from other AI apps.** Claude and other AI assistants can connect to monai to read your finances and suggest changes, which still wait for your approval in monai.

## Setup

You need Docker on Linux. On Mac or Windows, change the compose file to use `host.docker.internal` instead of host networking.

**1. Create your passwords** in `.env`:

```sh
for k in MONAI_API_KEY POSTGRES_PASSWORD MONAI_APPROVER_KEY; do
  echo "$k=$(python3 -c 'import secrets; print(secrets.token_hex(32))')" >> .env
done
chmod 600 .env
```

- `MONAI_API_KEY` lets other AI apps connect to monai. Any app holding it acts as the admin, so give it only to apps you trust.
- `MONAI_APPROVER_KEY` is what approves changes. **Never give it to another app**, so no app can approve its own changes.
- `MONAI_ADMIN_USERNAME` (optional, default `admin`) is the username of the first account. Set it before the first start.
- `MONAI_TRUSTED_HOSTS` (optional) lists other hostnames you open monai at, comma-separated, such as your tailnet name when you use `tailscale serve`. Without it, uploads and Inbox approvals only work at `127.0.0.1` or `localhost`.
- `MONAI_VISION_MAX_SIDE` (optional, default 1024) is the longest side of an image sent to the model. Raise it if your GPU handles larger images; on a small iGPU a larger image can crash Ollama.

**2. Start it:**

```sh
docker compose up -d --build
```

Open http://127.0.0.1:3001. monai can only be reached from the computer it runs on; from another computer, use `ssh -L 3001:127.0.0.1:3001 you@your-server`.

The assistant uses [Ollama](https://ollama.com), on your computer or Ollama Cloud. Pick the model in Settings.

**3. Sign in for the first time:**

```sh
docker exec monai-backend python -m backend.users reset-link admin
```

Use your `MONAI_ADMIN_USERNAME` instead of `admin` if you set one. Open the printed `/reset/...` path at your monai address, for example http://127.0.0.1:3001 or your tailnet name, and set a password of at least 10 characters. You are then signed in.

The same command recovers a forgotten password. It never creates a user. Upgrading from an earlier version ends every existing browser session, so run it once after the rebuild.

**Family members (optional).** Each person signs in with their own username and password.

- **Invite.** In Settings, People, choose Invite someone. You get a one-time link that works for 72 hours. It uses the address you have open, so make it from an address they can reach, such as your tailnet name.
- **What they see first.** Opening the invite, they pick a username and password, then a short setup walks them through their accounts, their investments and a first chat. They can skip it and come back with Finish setup in the menu.
- **Private by default.** In monai, each person sees only their own money.
- **Sharing.** To share a bank or cash account, choose Share account from its menu in Settings. The other person can then add, edit and delete its records and adjust its balance. Only the owner can rename it, delete it or change who it's shared with. A proposed change to its records or balance waits in both Inboxes, and the first answer decides. A change that also involves something private, such as another account or an investment, stays with the person who asked.
- **What the admin can read.** The admin has access to this server and its database, so the admin can technically read everything stored here. monai gives the admin no screen for reading anyone else's records. Backups hold everyone's data, and an app with `MONAI_API_KEY` acts as the admin.

**4. Optional: connect another AI app.** In Claude Desktop (through `mcp-remote`) or Claude Code, add `http://127.0.0.1:8001/mcp` with your `MONAI_API_KEY`.

To update, pull the latest code and run `docker compose up -d --build` again. How it's built: [ARCHITECTURE.md](ARCHITECTURE.md).

Upgrading an install that already has data to the version that adds owners: the backend stops on its first start and prints an ownership report instead of starting, and Docker keeps restarting it. Read the report with `docker compose logs backend`, then stop the restart loop with `docker compose stop backend`. Back up first with `docker exec monai-db pg_dump -U monai -Fc monai > ~/monai-backup.dump`, then start once with `MONAI_OWNERSHIP_026_APPLY=1 docker compose up -d --build`. That start gives all your existing data to the admin. Later starts need no flag.

## License

MIT
