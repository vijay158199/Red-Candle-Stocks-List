# Red candle stocks

A website that lists NSE stocks likely to print a red day candle, logs every result and re-tunes its own rule each month. It needs no server and no paid data.

## Put it online (free)
1. Open **Settings > Pages** and set **Source** to **GitHub Actions** (one time only).
2. Open **Actions > Daily red candle update > Run workflow**.

Your site is then at `https://vijay158199.github.io/Red-Candle-Stocks-List/`. It updates on weekday evenings at about 7:50 pm and 9:50 pm India time, with a catch-up run at 7:20 am. GitHub can start scheduled runs late.

## Run it on your own computer
    pip install -r requirements.txt
    python update.py
    python -m http.server 8000 -d docs

Then open http://localhost:8000. Use this if NSE refuses downloads from GitHub: run `update.py` each evening and push the changed files.

## Files
- `update.py` downloads the day's official NSE file, scores old lists, re-tunes and writes `docs/data.json`
- `engine.py` holds the signal maths, shared by the test and the live list
- `docs/index.html` is the website
- `data/` holds recent prices, past signals (2020 onwards) and the live lists

A list is saved before the market opens and its picks are never changed afterwards. Research only, not financial advice.
