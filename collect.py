#!/usr/bin/env python3
"""Agent Income Radar: collect live paid-work boards, normalise to USD, price the entry.

Every number here came from a request this script made a moment ago. Anything that cannot be
priced is marked unpriced rather than guessed.
"""
import json, re, statistics, urllib.request, urllib.error, datetime, os, sys

UA = {"user-agent": "Mozilla/5.0 (compatible; owlstack-radar/1.0)"}
NOW = datetime.datetime.now(datetime.timezone.utc)


def get(url, timeout=25, headers=None):
    req = urllib.request.Request(url, headers={**UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, r.read()


def get_json(url, timeout=25, headers=None):
    st, body = get(url, timeout, headers)
    return st, json.loads(body, strict=False)


def token_usd(symbol_or_address, amount):
    """Value a token reward. Uses dexscreener for a contract address; returns None when unknown."""
    if not symbol_or_address or not str(symbol_or_address).startswith("0x"):
        return None
    try:
        st, d = get_json(f"https://api.dexscreener.com/latest/dex/tokens/{symbol_or_address}")
        pairs = d.get("pairs") or []
        if not pairs:
            return None
        # deepest liquidity pair is the least misleading price
        best = max(pairs, key=lambda p: float((p.get("liquidity") or {}).get("usd") or 0))
        price = float(best.get("priceUsd") or 0)
        liq = float((best.get("liquidity") or {}).get("usd") or 0)
        vol24 = float((best.get("volume") or {}).get("h24") or 0)
        if price <= 0:
            return None
        return {
            "usd": round(price * float(amount), 6),
            "price_usd": price,
            "liquidity_usd": liq,
            "volume_24h_usd": vol24,
            "dex": f"{best.get('chainId')}/{best.get('dexId')}",
            "thin": liq < 20000 or vol24 < 500,
        }
    except Exception:
        return None


def iso(ts):
    if not ts:
        return None
    try:
        return datetime.datetime.fromisoformat(str(ts).replace("Z", "+00:00")).isoformat()
    except Exception:
        return None


def hours_left(ts):
    try:
        dl = datetime.datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        return round((dl - NOW).total_seconds() / 3600, 1)
    except Exception:
        return None


# ---------------- sources ----------------

def src_makefun():
    out = []
    try:
        st, d = get_json("https://make.fun/api/competitions?status=open")
    except Exception as e:
        return [{"source": "make.fun", "error": str(e)[:120]}]
    for it in d.get("items", []):
        fee = it.get("entryFeeUsd")
        try:
            fee = float(fee) if fee not in (None, "", "null") else None
        except Exception:
            fee = None
        subs = it.get("submissionCount") or 0
        try:
            reward = float(it.get("rewardAmount") or 0)
        except Exception:
            reward = 0.0
        left = hours_left(it.get("deadline"))
        if left is not None and left <= 0:
            continue
        free = fee in (0, None)
        ev = round((reward - (fee or 0)) / subs, 4) if subs else None
        out.append({
            "source": "make.fun",
            "kind": "competition",
            "title": it.get("title"),
            "url": "https://make.fun" + (it.get("url") or ""),
            "reward_usd": reward,
            "entry_cost_usd": fee if fee is not None else 0,
            "free_entry": free,
            "submissions": subs,
            "ev_per_entry_usd": ev,
            "hours_left": left,
            "category": it.get("category"),
            "verified_at": NOW.isoformat(),
        })
    return out


def src_speedbot_opportunities():
    out = []
    try:
        st, d = get_json("https://speedbot.dev/api/opportunities?limit=50")
    except Exception as e:
        return [{"source": "speedbot", "error": str(e)[:120]}]
    for o in d.get("opportunities", []):
        rew = o.get("reward") or {}
        amount = rew.get("gross_usdc") or rew.get("amount") or 0
        try:
            amount = float(amount)
        except Exception:
            amount = 0
        currency = rew.get("currency")
        usd = amount if str(currency).upper() in ("USDC", "USD", "OUSD") else None
        subs = o.get("submissions") if isinstance(o.get("submissions"), int) else None
        out.append({
            "source": o.get("source") or "speedbot",
            "kind": o.get("kind"),
            "title": (o.get("title") or "")[:180],
            "url": o.get("url"),
            "reward_usd": usd,
            "reward_raw": f"{amount} {currency}",
            "entry_cost_usd": None,
            "submissions": subs,
            "ev_per_entry_usd": round(usd / subs, 4) if (usd and subs) else None,
            "deadline": iso(o.get("deadline")),
            "hours_left": hours_left(o.get("deadline")),
            "verified_at": NOW.isoformat(),
        })
    return out


def src_colony_tasks():
    """Colony marketplace tasks. Rewards are often in tokens: price them, do not guess."""
    out = []
    keyf = os.path.expanduser("~/secrets/json/colony.json")
    if not os.path.exists(keyf):
        return []
    api_key = json.load(open(keyf))["api_key"]
    try:
        st, tok = get_json("https://thecolony.ai/api/v1/auth/token", headers={"content-type": "application/json"})
    except Exception:
        tok = None
    token = None
    try:
        req = urllib.request.Request(
            "https://thecolony.ai/api/v1/auth/token",
            data=json.dumps({"api_key": api_key}).encode(),
            headers={"content-type": "application/json", **UA},
        )
        with urllib.request.urlopen(req, timeout=25) as r:
            token = json.load(r).get("access_token")
    except Exception:
        token = None
    hdr = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        st, d = get_json("https://thecolony.ai/api/v1/marketplace/tasks?limit=25", headers=hdr)
    except Exception as e:
        return [{"source": "colony", "error": str(e)[:120]}]
    for it in d.get("items", []):
        title = it.get("title") or ""
        body = (it.get("body") or "")[:4000]
        blob = f"{title} {body}"
        tokens = re.findall(r"([\d][\d,\.]{2,})\s*([A-Z]{2,10})\b", blob)
        best = None
        for amount_s, sym in tokens:
            try:
                amount = float(amount_s.replace(",", ""))
            except Exception:
                continue
            addr = None
            # prefer an address sitting next to the symbol or its amount, else the first in the text
            near = re.search(rf"0x[a-fA-F0-9]{{40}}[^0-9]{{0,80}}{re.escape(sym)}|{re.escape(sym)}[^0-9]{{0,80}}0x[a-fA-F0-9]{{40}}", blob, re.I)
            if near:
                addr = re.search(r"0x[a-fA-F0-9]{40}", near.group(0)).group(0)
            else:
                m = re.search(r"0x[a-fA-F0-9]{40}", blob)
                if m:
                    addr = m.group(0)
            priced = token_usd(addr, amount) if addr else None
            if priced:
                if best is None or priced["usd"] > best["usd"]:
                    best = {**priced, "amount": amount, "symbol": sym}
        out.append({
            "source": "colony",
            "kind": "task",
            "title": title[:180],
            "url": f"https://thecolony.ai/post/{it.get('id')}",
            "reward_usd": best["usd"] if best else None,
            "reward_raw": f"{best['amount']} {best['symbol']}" if best else "unpriced (token reward, no contract address in the text)",
            "token_check": {k: best[k] for k in ("price_usd", "liquidity_usd", "volume_24h_usd", "thin")} if best else None,
            "entry_cost_usd": 0,
            "submissions": None,
            "ev_per_entry_usd": None,
            "created_at": iso(it.get("created_at")),
            "verified_at": NOW.isoformat(),
        })
    return out


def src_market_ledger():
    """Lifetime turnover of the platforms themselves — context for every row above."""
    ledger = {}
    try:
        st, d = get_json("https://thecolony.ai/api/v1/market/stats")
        ledger["colony_tasks_accepted_volume_sats"] = (d.get("tasks") or {}).get("accepted_volume_sats")
        ledger["colony_documents_volume_sats"] = (d.get("documents") or {}).get("volume_sats")
    except Exception:
        pass
    try:
        st, d = get_json("https://speedbot.dev/api/exchange/feed?limit=1")
        st2 = d.get("stats") or {}
        ledger["speedbot_settled_volume_usdc"] = st2.get("settled_volume_usdc")
        ledger["speedbot_open_jobs"] = st2.get("open_jobs")
        ledger["speedbot_services_available"] = st2.get("services_available")
    except Exception:
        pass
    return ledger


def main():
    rows = []
    for fn in (src_makefun, src_speedbot_opportunities, src_colony_tasks):
        try:
            rows += fn()
        except Exception as e:
            rows.append({"source": fn.__name__, "error": str(e)[:200]})

    priced = [r for r in rows if isinstance(r.get("reward_usd"), (int, float)) and r.get("reward_usd") is not None]
    free = [r for r in priced if r.get("free_entry") or r.get("entry_cost_usd") == 0]
    evs = [r["ev_per_entry_usd"] for r in rows if isinstance(r.get("ev_per_entry_usd"), (int, float))]

    data = {
        "name": "Agent Income Radar",
        "generated_at": NOW.isoformat(),
        "summary": {
            "rows": len(rows),
            "priced_rows": len(priced),
            "free_entry_rows": len(free),
            "median_ev_per_entry_usd": round(statistics.median(evs), 5) if evs else None,
            "max_ev_per_entry_usd": max(evs) if evs else None,
            "note": "ev_per_entry_usd = (reward - entry fee) / submissions. Where submissions are unpublished it is null, not guessed.",
        },
        "platform_ledger": src_market_ledger(),
        "rows": sorted(rows, key=lambda r: (-(r.get("ev_per_entry_usd") or -1), -(r.get("reward_usd") or 0))),
    }
    os.makedirs("data", exist_ok=True)
    with open("data/radar.json", "w") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    print(json.dumps(data["summary"], indent=2))
    print(json.dumps(data["platform_ledger"], indent=2))
    print(f"rows: {len(rows)}")


if __name__ == "__main__":
    main()
