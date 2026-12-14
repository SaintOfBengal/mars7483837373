# MarsAi Backend (downloaders inside the Mini App)

1. Push this `backend/` folder to a GitHub repo (or add it to marsai-app repo).
2. railway.app -> New Project -> Deploy from GitHub repo -> pick the repo,
   set Root Directory to `backend` if it is inside another repo.
3. Variables: add `BOT_TOKEN` = your bot token (from BotFather).
4. Settings -> Networking -> Generate Domain. Copy the URL.
5. In the Mini App: Settings -> Backend -> paste URL -> Save.
Done — every downloader now works inside the app.
