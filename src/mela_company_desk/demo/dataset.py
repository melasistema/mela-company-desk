"""Two years of business of Officina Demo S.r.l., the company of ``config.example``.

Everything is counted in days before a reference day, so that "the last 3 months" always finds
something, and the planted situations hold on any day. Nothing is random: the same day gives
the same rows.

Nobody here exists. The VAT numbers and IBANs have check digits that can never be valid, and
the mail addresses use ``example.com``.

The planted situations, each with a known answer:

- Meccanica Falconi is the top supplier over 3 months, Acciaierie Valdoro over 6, and Macchine
  Utensili Corvara, who delivered a machine, over 12.
- Meccanica Falconi and Meccanica Falcone are two different suppliers.
- Acciaierie Valdoro sent a credit note; Nastri Quarzano received one.
- Riduttori Valmarina pays late, Carpenteria Altolago stopped paying four months ago, and
  Valvole Pregnana paid half of one invoice. Every other customer pays when due, or before.
- Utensileria Montebruno sent one invoice twice, under two numbers.
- Lubrificanti Nordalpe and Imballaggi Serravento have the same IBAN.
- Lubrificanti Nordalpe sent an invoice without an order, and Trasporti Rivachiara one above
  its order.
- Trattamenti Solvara is both a supplier and a customer.
- Toolmark Precision bills in US dollars.
"""

from __future__ import annotations

import zlib
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

Value = str | int | Decimal | date | None
#: The fields of an entity as ``canonical.py`` names them, plus ``source_id``. A reference holds
#: the ``source_id`` of the row it points to.
Row = dict[str, Value]
Dataset = dict[str, list[Row]]

DAYS = 730
_CENT = Decimal("0.01")


@dataclass(frozen=True)
class Item:
    description: str
    price: str
    quantity: int
    cost_center: str | None = None


@dataclass(frozen=True)
class Company:
    code: str
    name: str
    city: str
    contact: str
    job_title: str
    country: str = "IT"
    currency: str = "EUR"


@dataclass(frozen=True)
class Trade:
    """What is bought from a supplier, or sold to a customer, and how often."""

    company: str
    #: An invoice every so many days, the latest one ``offset`` days ago.
    every: int
    offset: int
    terms: int
    items: tuple[Item, ...]
    #: How a supplier numbers its invoices.
    number: str = ""


COMPANIES = (
    Company("V001", "Acciaierie Valdoro S.r.l.", "Brescia", "Marta Ghislanzi", "Sales manager"),
    Company("V002", "Energia Pianalta S.p.A.", "Milano", "Ufficio Clienti", "Customer service"),
    Company("V003", "Utensileria Montebruno S.p.A.", "Torino", "Ivo Carmagnani", "Sales"),
    Company("V004", "Trasporti Rivachiara S.r.l.", "Verona", "Nadia Bortolazzo", "Dispatcher"),
    Company("V005", "Meccanica Falconi S.r.l.", "Bergamo", "Dario Falconi", "Owner"),
    Company("V006", "Meccanica Falcone S.n.c.", "Lecco", "Rita Falcone", "Owner"),
    Company("V007", "Trattamenti Solvara S.r.l.", "Modena", "Elio Tassinari", "Plant manager"),
    Company("V008", "Lubrificanti Nordalpe S.r.l.", "Trento", "Greta Zeni", "Sales"),
    Company("V009", "Imballaggi Serravento S.r.l.", "Padova", "Ugo Marangon", "Sales"),
    Company("V010", "Macchine Utensili Corvara S.p.A.", "Piacenza", "Silvia Rebecchi", "Service"),
    Company("V011", "Toolmark Precision Inc.", "Dayton", "Casey Holloway", "Account manager",
            country="US", currency="USD"),
    Company("V012", "Pulizie Lucente S.r.l.", "Brescia", "Teresa Gavazzi", "Coordinator"),
    Company("C001", "Pompe Castelverde S.p.A.", "Cremona", "Aldo Fieschi", "Purchasing manager"),
    Company("C002", "Riduttori Valmarina S.r.l.", "Treviso", "Lia Zanardo", "Purchasing"),
    Company("C003", "Carpenteria Altolago S.r.l.", "Como", "Bruno Casartelli", "Owner"),
    Company("C004", "Valvole Pregnana S.r.l.", "Novara", "Ines Agnelotti", "Administration"),
    Company("C005", "Lindenthal Antriebstechnik GmbH", "Ulm", "Jonas Breitner", "Einkauf",
            country="DE"),
    Company("C006", "Ascensori Belcolle S.r.l.", "Bologna", "Piera Montanari", "Purchasing"),
    Company("C007", "Nastri Quarzano S.r.l.", "Vicenza", "Tullio Dalla Costa", "Purchasing"),
    Company("C008", "Macchine Agricole Fontelunga S.r.l.", "Mantova", "Olga Bellini", "Buyer"),
    Company("C009", "Oleodinamica Terravecchia S.r.l.", "Reggio Emilia", "Remo Iotti", "Buyer"),
)

PURCHASES = (
    Trade("V001", 14, 6, 60, (
        Item("Steel bar C45, diameter 60 mm, kg", "1.48", 3600, "production"),
        Item("Steel plate S355, 20 mm, kg", "1.32", 2800, "production")), "{yy}/{n:04}"),
    Trade("V002", 30, 8, 20, (
        Item("Electricity, kWh", "0.2150", 29000, "energy"),
        Item("Grid and metering", "410.00", 1, "energy")), "E{yyyy}{n:05}"),
    Trade("V003", 21, 4, 60, (
        Item("Carbide inserts, box of 10", "86.40", 24, "tools"),
        Item("End mill 12 mm", "47.90", 15, "tools")), "{n}/{yyyy}"),
    Trade("V004", 15, 3, 30, (
        Item("Groupage transport, pallet", "68.00", 22, "logistics"),), "FV{yy}-{n:05}"),
    Trade("V005", 30, 10, 60, (
        Item("Turning on customer material (conto lavoro), hour", "42.00", 140, "production"),),
        "{n}"),
    Trade("V006", 45, 17, 30, (
        Item("Milling on customer material (conto lavoro), hour", "39.50", 62, "production"),),
        "{n}/A"),
    Trade("V007", 30, 12, 60, (
        Item("Hardening and tempering, kg", "1.15", 2100, "production"),), "TT-{yy}-{n:04}"),
    Trade("V008", 45, 15, 30, (
        Item("Cutting fluid, 200 l drum", "612.00", 2, "production"),
        Item("Hydraulic oil ISO 46, 20 l", "74.00", 6, "maintenance")), "{yyyy}-{n:04}"),
    Trade("V009", 60, 21, 30, (
        Item("Wooden crate 120x80", "31.50", 45, "logistics"),), "{n:05}"),
    Trade("V010", 90, 20, 30, (
        Item("Scheduled maintenance, machining centre", "1480.00", 1, "maintenance"),),
        "MC{yy}/{n:04}"),
    Trade("V011", 60, 26, 45, (
        Item("Boring head, spare cartridge", "318.00", 9, "tools"),), "INV-{n:06}"),
    Trade("V012", 30, 5, 30, (
        Item("Cleaning of offices and workshop, month", "890.00", 1, "general"),), "{n}/{yy}"),
)

SALES = (
    Trade("C001", 15, 7, 60, (
        Item("Pump shaft PS-40", "58.00", 170), Item("Flange FL-125", "23.50", 210))),
    Trade("C002", 30, 5, 30, (Item("Gear blank GB-88", "36.00", 260),)),
    Trade("C003", 30, 12, 30, (Item("Bearing housing BH-70", "74.00", 90),)),
    Trade("C004", 30, 9, 30, (Item("Valve body VB-32", "49.00", 150),)),
    Trade("C005", 30, 14, 30, (Item("Coupling hub CH-55", "66.00", 190),)),
    Trade("C006", 45, 11, 60, (Item("Guide shoe GS-16", "18.50", 320),)),
    Trade("C007", 30, 16, 60, (Item("Roller end cap RC-89", "7.90", 1100),)),
    Trade("C008", 45, 23, 60, (Item("Hitch pin HP-28", "12.40", 640),)),
    Trade("C009", 30, 18, 60, (Item("Cylinder head CY-63", "41.00", 175),)),
    Trade("V007", 90, 25, 30, (Item("Hardening fixture HF-1", "295.00", 6),)),
)

_SHARED_IBAN = {"V009": "V008"}
_SEGMENTS = ("machinery", "automotive", "energy")
_OWNERS = ("Franca Moroder", "Pietro Lanza")


def build(as_of: date) -> Dataset:
    return _Builder(as_of).data


def _spread(*key: object) -> Decimal:
    """A stable factor from 0.85 to 1.15."""
    return Decimal(85 + zlib.crc32(repr(key).encode()) % 31) / 100


def _vat_id(company: Company) -> str | None:
    n = COMPANIES.index(company) + 1
    if company.country == "IT":
        digits = f"{n:07}000"
        total = sum(int(d) if i % 2 == 0 else sum(divmod(2 * int(d), 10))
                    for i, d in enumerate(digits))
        return f"IT{digits}{(1 - total) % 10}"  # the valid check digit is (-total) % 10
    return f"DE{n:09}" if company.country == "DE" else None


def _iban(company: Company) -> str | None:
    code = _SHARED_IBAN.get(company.code, company.code)
    n = next(i for i, c in enumerate(COMPANIES, 1) if c.code == code)
    # Real check digits go from 02 to 98.
    return {"IT": f"IT00X0000000000{n:012}", "DE": f"DE00{n:018}"}.get(company.country)


class _Builder:
    def __init__(self, as_of: date) -> None:
        self.as_of = as_of
        self.companies = {c.code: c for c in COMPANIES}
        self.data: Dataset = {entity: [] for entity in (
            "companies", "accounts", "contacts", "purchase_orders", "sales_orders",
            "invoices", "invoice_lines", "payments")}
        self._master_data()
        for trade in PURCHASES:
            self._trade(trade, "received")
        for trade in SALES:
            self._trade(trade, "issued")
        self._extras()
        self._number("purchase_orders", "order_date", "OA")
        self._number("sales_orders", "order_date", "OV")
        self._number("invoices", "invoice_date", "FT", lambda row: row["direction"] == "issued")

    def day(self, ago: int) -> date:
        """A working day: one that falls on a weekend moves to the Friday before."""
        day = self.as_of - timedelta(days=ago)
        return day - timedelta(days=max(0, day.weekday() - 4))

    def _master_data(self) -> None:
        for n, c in enumerate(COMPANIES, 1):
            domain = f"{c.name.split()[1 if c.country == 'IT' else 0].lower()}.example.com"
            phone = f"+39 000 {n:07}"
            self.data["companies"].append({
                "source_id": c.code, "name": c.name, "vat_id": _vat_id(c),
                "tax_id": f"00-{n:07}" if c.country == "US" else None, "iban": _iban(c),
                "country": c.country, "city": c.city, "email": f"info@{domain}", "phone": phone})
            self.data["contacts"].append({
                "source_id": f"P-{c.code}", "company": c.code, "name": c.contact,
                "email": f"{c.contact.lower().replace(' ', '.')}@{domain}", "phone": phone,
                "job_title": c.job_title})
        for n, trade in enumerate(SALES, 1):
            c = self.companies[trade.company]
            self.data["accounts"].append({
                "source_id": f"A-{n:03}", "company": c.code,
                # As a salesperson types it: without the legal form.
                "name": c.name.rsplit(" ", 1)[0], "vat_id": _vat_id(c),
                "email": None, "phone": None, "owner": _OWNERS[n % 2],
                "segment": _SEGMENTS[n % 3],
                "status": "on hold" if c.code == "C003" else "active"})

    # -- orders, invoices and payments ----------------------------------------

    def _trade(self, trade: Trade, direction: str) -> None:
        lead = 12 if direction == "received" else 20
        # From one that is ordered but not invoiced yet, back to two years ago.
        for n, ago in enumerate(range(trade.offset - trade.every, DAYS + 1, trade.every)):
            if ago + lead < 0:
                continue
            lines = [(i, (i.quantity * _spread(trade.company, n, i.description)).quantize(1)
                      if i.quantity > 1 else Decimal(1)) for i in trade.items]
            # The S keeps a sale apart from a purchase, for a company that is on both sides.
            key = f"{trade.company}-{'S' if direction == 'issued' else ''}{n:03}"
            order = self._order(key, trade.company, direction, ago, lead, lines)
            if ago < 0:
                continue
            if key == "V004-002":  # billed above the order
                lines.append((Item("Waiting time at unloading", "185.00", 1, "logistics"),
                              Decimal(1)))
            self._invoice(key, trade, direction, ago, lines, order)

    def _extras(self) -> None:
        """What does not come from the regular rhythm of a supplier or customer."""
        supplier = {t.company: t for t in PURCHASES}
        customer = {t.company: t for t in SALES}

        def buy(code: str, name: str, ago: int, item: Item, ordered: bool = True) -> None:
            lines = [(item, Decimal(item.quantity))]
            order = self._order(name, code, "received", ago, 25, lines) if ordered else None
            self._invoice(name, supplier[code], "received", ago, lines, order)

        buy("V005", "V005-series", 28,
            Item("Turning, series for order overflow (conto lavoro)", "31.00", 2000, "production"))
        buy("V010", "V010-machine", 305,
            Item("Machining centre MC-500, delivered and installed", "265000.00", 1, "production"))
        buy("V008", "V008-no-order", 55,
            Item("Analysis of used oils", "740.00", 1, "maintenance"), ordered=False)

        # The invoice of 25 days ago, sent again.
        self._invoice("V003-again", supplier["V003"], "received", 22,
                      self._lines_of("V003-002"), "V003-002")

        steel, caps = supplier["V001"].items[0], customer["C007"].items[0]
        self._invoice("V001-credit", supplier["V001"], "received", 13,
                      [(steel, Decimal(1500))], "V001-002", "credit_note")
        self._invoice("C007-credit", customer["C007"], "issued", 35,
                      [(caps, Decimal(120))], "C007-S002", "credit_note")

    def _lines_of(self, invoice: str) -> list[tuple[Item, Decimal]]:
        return [(Item(str(r["description"]), str(r["unit_price"]), 0, _text(r["cost_center"])),
                 Decimal(str(r["quantity"])))
                for r in self.data["invoice_lines"] if r["invoice"] == invoice]

    def _order(self, key: str, code: str, direction: str, ago: int, lead: int,
               lines: list[tuple[Item, Decimal]]) -> str:
        entity = "purchase_orders" if direction == "received" else "sales_orders"
        self.data[entity].append({
            "source_id": key, "company": code, "number": None, "order_date": self.day(ago + lead),
            "total_net": sum((_net(*line) for line in lines), Decimal(0)),
            "currency": self.companies[code].currency,
            "status": "open" if ago < 0 else "closed"})
        return key

    def _invoice(self, key: str, trade: Trade, direction: str, ago: int,
                 lines: list[tuple[Item, Decimal]], order: str | None,
                 doc_type: str = "invoice") -> None:
        company = self.companies[trade.company]
        rate = Decimal(22 if company.country == "IT" else 0)
        net = sum((_net(*line) for line in lines), Decimal(0))
        gross = net + (net * rate / 100).quantize(_CENT)
        day = self.day(ago)
        due = day + timedelta(days=trade.terms) if doc_type == "invoice" else None
        centers = {item.cost_center for item, _ in lines}
        self.data["invoices"].append({
            "source_id": key, "company": trade.company, "direction": direction,
            "doc_type": doc_type,
            # A supplier's numbers grow over the year: we see only those it sends to us.
            "number": trade.number.format(
                yy=f"{day:%y}", yyyy=day.year, n=day.timetuple().tm_yday * 3),
            "invoice_date": day, "due_date": due, "net": net, "vat": gross - net, "gross": gross,
            "currency": company.currency,
            "cost_center": centers.pop() if len(centers) == 1 else None,
            "purchase_order": order if direction == "received" else None})
        for n, (item, quantity) in enumerate(lines, 1):
            self.data["invoice_lines"].append({
                "source_id": f"{key}/{n}", "invoice": key, "line_no": n,
                "description": item.description, "quantity": quantity,
                "unit_price": Decimal(item.price), "net": _net(item, quantity), "vat_rate": rate,
                "cost_center": item.cost_center})

        amount, method = gross, "bank transfer"
        paid_on: date | None
        if due is None:  # a credit note is set off against what is owed, on the day it is made
            paid_on, method = day, "set-off"
        else:
            paid_on = _paid(key, trade.company, direction, ago, day, due)
            if key == "C004-S003":
                amount = (gross / 2).quantize(_CENT)
        if paid_on is not None and paid_on <= self.as_of:
            self.data["payments"].append({
                "source_id": f"PAY-{key}", "invoice": key, "paid_on": paid_on, "amount": amount,
                "currency": company.currency, "method": method})

    def _number(self, entity: str, by: str, prefix: str,
                which: Callable[[Row], bool] = lambda row: True) -> None:
        """Our own numbers: one sequence per year, in the order of the dates."""
        rows = sorted((r for r in self.data[entity] if which(r)),
                      key=lambda r: (str(r[by]), str(r["source_id"])))
        used: Counter[str] = Counter()
        for row in rows:
            year = str(row[by])[:4]
            used[year] += 1
            row["number"] = f"{prefix}-{year}-{used[year]:04}"


def _paid(key: str, code: str, direction: str, ago: int, day: date, due: date) -> date | None:
    if direction == "issued":
        if code == "C003" and ago <= 120:
            return None
        if code == "C002":
            return due + timedelta(days=10 + zlib.crc32(key.encode()) % 31)
        if code == "C005":  # pays in advance
            return day
    return due


def _net(item: Item, quantity: Decimal) -> Decimal:
    return (Decimal(item.price) * quantity).quantize(_CENT)


def _text(value: Value) -> str | None:
    return None if value is None else str(value)
