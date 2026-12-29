"""Local server: serves the chart page and proxies Yahoo Finance (browsers block it via CORS).
Index futures are delayed ~10 min on Yahoo, so their newest minutes are filled from Hyperliquid's
real-time perpetual on the same index, rescaled to the futures price level. The same feed fills holes
in Yahoo's history (nights, weekends, missing hours), so there is an estimate for any time.
To add a fund: list its symbols here and in FUNDS in index.html.
Run: python server.py   then open http://localhost:8765"""
import http.server, urllib.request, urllib.parse, json, os, time
from bisect import bisect_right

HERE = os.path.dirname(os.path.abspath(__file__))
ETFS = {"QQQA.SW", "SPYL.L"}
PERPS = {"NQ=F": "xyz:XYZ100", "ES=F": "xyz:SP500"}  # futures -> live perpetual on the same index

def perp_bars(coin, interval, start):
    """[(start time, close)] for a perpetual from `start` to now."""
    query = {"type": "candleSnapshot", "req": {"coin": coin, "interval": interval,
             "startTime": int(start * 1000), "endTime": int(time.time() * 1000)}}
    req = urllib.request.Request("https://api.hyperliquid.xyz/info", data=json.dumps(query).encode(),
                                 headers={"Content-Type": "application/json"})
    return [(b["t"] // 1000, float(b["c"])) for b in json.load(urllib.request.urlopen(req, timeout=5))]

_history = {}  # coin -> (fetched at, bars)

def fill_gaps(body, coin):
    """Fill holes over 10 min, and the days before Yahoo's futures history starts, from 5-minute perpetual bars."""
    if coin not in _history or time.time() - _history[coin][0] > 300:
        # a 5m bar closes in its 5th minute; date it there, matching how 1m bars are dated
        _history[coin] = (time.time(), [(t + 240, c) for t, c in perp_bars(coin, "5m", time.time() - 8 * 86400)])
    bars, data = _history[coin][1], json.loads(body)
    res = data["chart"]["result"][0]
    pts = [(t, c) for t, c in zip(res["timestamp"], res["indicators"]["quote"][0]["close"]) if c is not None]
    times = [t for t, _ in bars]
    def ratio(t, p):  # futures price / perpetual price at t
        return p / bars[max(0, bisect_right(times, t) - 1)][1]
    first = ratio(*pts[0])
    out = [(t, round(c * first, 2)) for t, c in bars if t < pts[0][0]] + [pts[0]]
    for a, b in zip(pts, pts[1:]):
        if b[0] - a[0] > 600:
            ra, rb = ratio(*a), ratio(*b)  # slide between both ends so the fill meets the futures on each side
            out += [(t, round(c * (ra + (rb - ra) * (t - a[0]) / (b[0] - a[0])), 2)) for t, c in bars if a[0] < t < b[0]]
        out.append(b)
    res["timestamp"] = [t for t, _ in out]
    res["indicators"]["quote"] = [{"close": [c for _, c in out]}]
    return json.dumps(data).encode()

def add_live(body, coin):
    """Append real-time points after Yahoo's last complete futures minute, in Yahoo's response shape."""
    data = json.loads(body)
    res = data["chart"]["result"][0]
    ts, close = res["timestamp"], res["indicators"]["quote"][0]["close"]
    # anchor on a whole-minute bar; Yahoo's trailing off-minute point is a partial quote
    i = next(i for i in range(len(ts) - 1, -1, -1) if close[i] is not None and ts[i] % 60 == 0)
    t0, p0 = ts[i], close[i]
    bars = perp_bars(coin, "1m", t0 - 300)
    base = [c for t, c in bars if t <= t0]
    newer = [(t, c) for t, c in bars if t > t0]
    if not base or not newer:
        return body
    scale = p0 / base[-1]
    res["timestamp"] = ts[:i + 1] + [t for t, _ in newer]
    res["indicators"]["quote"] = [{"close": close[:i + 1] + [round(c * scale, 2) for _, c in newer]}]
    res["meta"]["liveFrom"] = t0
    return json.dumps(data).encode()

class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        if u.path == "/api/chart":
            sym = urllib.parse.parse_qs(u.query).get("symbol", [""])[0]
            if sym not in ETFS and sym not in PERPS:
                return self.send(400, b'{"error":"symbol not allowed"}', "application/json")
            # 5d so a closed fund still has its previous session, and futures have history back to that print
            url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(sym)}?interval=1m&range=5d"
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
                body = urllib.request.urlopen(req, timeout=10).read()
                if sym in PERPS:
                    for step in (add_live, fill_gaps):
                        try:
                            body = step(body, PERPS[sym])
                        except Exception:
                            pass  # perpetual feed unavailable: serve what Yahoo has
                return self.send(200, body, "application/json")
            except Exception as e:
                return self.send(502, json.dumps({"error": str(e)}).encode(), "application/json")
        with open(os.path.join(HERE, "index.html"), "rb") as f:
            self.send(200, f.read(), "text/html; charset=utf-8")

    def send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a): pass

if __name__ == "__main__":
    print("Open http://localhost:8765")
    http.server.ThreadingHTTPServer(("127.0.0.1", 8765), H).serve_forever()
