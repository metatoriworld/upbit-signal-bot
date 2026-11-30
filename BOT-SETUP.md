# Turtle Telegram worker
For the requested GitHub scheduled-alert setup, use [README.md](README.md). The instructions below apply only to the older, separate always-on worker. Never run both workers with the same bot token.

The existing GitHub Pages scanner is unchanged. This separate worker requires a continuously running host; GitHub Pages and scheduled Actions cannot guarantee real-time monitoring.

1. Create a bot with @BotFather and send it /start in a private chat.
2. Set TELEGRAM_BOT_TOKEN in the host's private environment (never commit credentials). Run python telegram_bot.py --chat-id with that environment to print the private chat ID. Set TELEGRAM_CHAT_ID to your own ID. Do not authorize other users.
3. Run the Dockerfile on an always-on host with a persistent volume mounted at /state, or install requirements-bot.txt and run python telegram_bot.py with a persistent TURTLE_DB path. Use only one bot instance. Do not run a webhook for the same bot. Configure the host to restart on failure.
4. Verify /상태 and /보유. The first analysis needs to collect all daily candles. Send /매수 BTC 60000 to register an actual entry (example); /종료 BTC or /종료 BTC 65000 to stop exit tracking. No exchange orders are placed.

Daily boundary: UTC midnight (09:00 KST). Prior 55 completed daily candles for high; prior 20 for low; simple mean of 20 true ranges for ATR, matching the original scanner. Stop = max(initial entry minus 2 ATR, prior stop, latest 20-day low). One breakout alert per market per UTC trading day; one exit alert per continuous breach, rearmed on recovery. New listings are discovered periodically. Startup and reconnect can miss transient prices; internet and Telegram delivery can be delayed. The bot uses public Upbit market data and does not require Upbit trading credentials. The SQLite database is private and must not be committed.
