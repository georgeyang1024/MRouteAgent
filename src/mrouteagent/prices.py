"""Model prices and the estimated bill (ADR 0105).

Every price is in yuan per million tokens: `input` for the input that missed
the cache, `cache` for the input that hit it (None: it goes at the input
price), `output` for the output. A model carries its current price; the
`model_prices` table keeps, per usage label ("provider/model", the name
`model_usage` logs) and local day, the price that day went by, so a past day is
billed at the price of its own day.

A provider named Magpie (or "Magpie …") is a gateway that prices every call
itself: its models carry no price here and are billed at what its request log
says, read by `magpie.py` (ADR 0105).
"""

from __future__ import annotations

import bisect
import json
import re
import time
from functools import lru_cache
from pathlib import Path

PRICES_FILE = Path(__file__).with_name("model_prices.json")
FIELDS = ("input", "output", "cache")
# The one-time fill of the models that had no price when this arrived.
FILLED_FLAG = "model_prices_filled"


@lru_cache(maxsize=1)
def table() -> dict:
    """The built-in default price table as shipped, parsed once: read it, never change it."""
    return json.loads(PRICES_FILE.read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def _rules() -> tuple:
    return tuple((re.compile(rule["pattern"], re.IGNORECASE), rule) for rule in table()["rules"])


def is_magpie(provider_name: str | None) -> bool:
    """A provider whose calls are billed from Magpie's own request log."""
    return (provider_name or "").strip().lower().startswith("magpie")


def is_magpie_label(name: str | None) -> bool:
    """The same for a usage label, "provider/model"."""
    return is_magpie((name or "").split("/", 1)[0]) if "/" in (name or "") else False


CURRENCIES = ("CNY", "USD")


def currency(db) -> str:
    """The currency the panel and the API show amounts in (ADR 0105)."""
    value = db.get_setting("currency")
    return value if value in CURRENCIES else "CNY"


def usd_cny() -> float:
    """Yuan per dollar: the default price table's fixed rate."""
    return float(table()["usd_cny"])


class Money:
    """The chosen currency, read once for a request, at today's dollar rate:
    how a stored price (yuan) is shown and a typed one stored (ADR 0105)."""

    def __init__(self, db):
        self.currency = currency(db)
        self.rate = usd_cny()

    def shown(self, yuan: float | None) -> float | None:
        if yuan is None:
            return None
        return round(yuan / self.rate, 6) if self.currency == "USD" else yuan

    def stored(self, amount: float | None) -> float | None:
        if amount is None:
            return None
        return amount * self.rate if self.currency == "USD" else amount


def shown(db, yuan: float | None) -> float | None:
    """A stored amount (yuan) in the chosen currency."""
    return Money(db).shown(yuan)


def stored(db, amount: float | None) -> float | None:
    """An amount typed in the chosen currency, as stored (yuan)."""
    return Money(db).stored(amount)


def record_rate(db) -> bool:
    """Write today's dollar rate when the default price table's differs from
    the last one written, so every day keeps the rate it went by (ADR 0105).
    Run at start: the table only changes with a release."""
    rate = usd_cny()
    last = db.one("SELECT usd_cny FROM fx_rates ORDER BY day DESC LIMIT 1")
    if last is not None and last["usd_cny"] == rate:
        return False
    db.execute("INSERT INTO fx_rates(day, usd_cny) VALUES(?, ?) "
               "ON CONFLICT(day) DO UPDATE SET usd_cny = excluded.usd_cny", (today(), rate))
    return True


class RateBook:
    """The dollar rate of a day: the latest written on or before it, the
    earliest for a day before them all, the table's own when none is written."""

    def __init__(self, db):
        rows = db.all("SELECT day, usd_cny FROM fx_rates ORDER BY day")
        self._days = [r["day"] for r in rows]
        self._rates = [float(r["usd_cny"]) for r in rows]

    def at(self, day: str) -> float:
        if not self._days:
            return usd_cny()
        return self._rates[max(bisect.bisect_right(self._days, day) - 1, 0)]


def guess(model: str) -> dict | None:
    """The first rule of the default price table whose pattern is found in the
    model ID (case ignored, provider name not part of it), or None."""
    for rx, rule in _rules():
        if rx.search(model or ""):
            return {"input": rule["input"], "output": rule["output"], "cache": rule.get("cache"),
                    "pattern": rule["pattern"], "source": rule.get("source", "")}
    return None


def today() -> str:
    """The local calendar day, the way the statistics group by it."""
    return time.strftime("%Y-%m-%d", time.localtime())


def check(values: dict) -> tuple[float | None, float | None, float | None]:
    """A model's three prices as saved: input and output both set or both
    empty, none negative. Raises ValueError with a message for the panel."""
    def num(key: str) -> float | None:
        value = values.get(key)
        if value is None or value == "":
            return None
        try:
            n = float(value)
        except (TypeError, ValueError):
            raise ValueError(f"{key} must be a number")
        if n < 0 or n != n or n == float("inf"):
            raise ValueError(f"{key} must be 0 or more")
        return n
    inp, out, cache = num("price_input"), num("price_output"), num("price_cache")
    if (inp is None) != (out is None):
        raise ValueError("price_input and price_output must both be set or both be empty")
    if inp is None and cache is not None:
        raise ValueError("price_cache needs price_input and price_output")
    return inp, out, cache


def label(db, model_id: int) -> tuple[str, tuple] | None:
    """The usage label of a model and its current price."""
    row = db.one("SELECT m.model, m.price_input, m.price_output, m.price_cache, p.name AS provider_name "
                 "FROM models m JOIN providers p ON p.id = m.provider_id WHERE m.id = ?", (model_id,))
    if row is None:
        return None
    return f"{row['provider_name']}/{row['model']}", (row["price_input"], row["price_output"], row["price_cache"])


def sync(db, model_id: int) -> None:
    """Record the model's price for today under its label when it differs from
    what the label goes by today (ADR 0105): a new model, a changed price, a
    renamed model or provider. Several changes in one day: the last one counts."""
    found = label(db, model_id)
    if found is None or is_magpie_label(found[0]):
        return  # Magpie bills its calls itself
    name, price = found
    book = PriceBook(db, name)
    if book.has(name) and book.raw(name, today()) == price:
        return
    if not book.has(name) and price[0] is None:
        return  # never priced and still not: nothing to remember
    db.execute("INSERT INTO model_prices(model, day, input, output, cache) VALUES(?, ?, ?, ?, ?) "
               "ON CONFLICT(model, day) DO UPDATE SET input = excluded.input, output = excluded.output, "
               "cache = excluded.cache", (name, today(), *price))


def apply_guess(db, model_id: int) -> bool:
    """Give a model without a price the default table's price for its ID, and
    record it. True when a price was found."""
    row = db.one("SELECT m.model, m.price_input, p.name AS provider_name FROM models m "
                 "JOIN providers p ON p.id = m.provider_id WHERE m.id = ?", (model_id,))
    if row is None or row["price_input"] is not None or is_magpie(row["provider_name"]):
        return False
    found = guess(row["model"])
    if found is None:
        return False
    db.execute("UPDATE models SET price_input = ?, price_output = ?, price_cache = ? WHERE id = ?",
               (found["input"], found["output"], found["cache"], model_id))
    sync(db, model_id)
    return True


def fill_existing(db) -> int:
    """Once, when prices arrive (ADR 0105): every model that has no price gets
    the default table's. Later a price the user cleared stays cleared."""
    if db.get_setting(FILLED_FLAG):
        return 0
    filled = sum(apply_guess(db, row["id"]) for row in db.all("SELECT id FROM models WHERE price_input IS NULL"))
    db.set_setting(FILLED_FLAG, True)
    return filled


def cost(price: tuple, prompt: int, completion: int, cached: int) -> float:
    """Yuan for one call: the input that missed the cache, the input that hit
    it (at the input price when the cache price is unset), and the output."""
    inp, out, cache = price
    cached = min(max(int(cached or 0), 0), max(int(prompt or 0), 0))
    rate = inp if cache is None else cache
    return ((int(prompt or 0) - cached) * inp + cached * rate + int(completion or 0) * out) / 1_000_000


class PriceBook:
    """Every label's price history, to look up the price of a day: the latest
    record on or before it, or the earliest record when the day comes before
    all of them (ADR 0105). A record with no price means not billed from then."""

    def __init__(self, db, name: str | None = None):
        """Every label's history, or only `name`'s."""
        self._days: dict[str, list[str]] = {}
        self._prices: dict[str, list[tuple]] = {}
        where, params = ("WHERE model = ?", (name,)) if name is not None else ("", ())
        for row in db.all(f"SELECT model, day, input, output, cache FROM model_prices {where} ORDER BY model, day",
                          params):
            self._days.setdefault(row["model"], []).append(row["day"])
            self._prices.setdefault(row["model"], []).append((row["input"], row["output"], row["cache"]))

    def has(self, name: str) -> bool:
        return name in self._days

    def raw(self, name: str, day: str) -> tuple | None:
        days = self._days.get(name)
        if not days:
            return None
        i = bisect.bisect_right(days, day) - 1
        return self._prices[name][max(i, 0)]

    def at(self, name: str, day: str) -> tuple | None:
        """The price `name` went by on `day`, or None when it is not billed."""
        price = self.raw(name, day)
        return price if price and price[0] is not None and price[1] is not None else None
