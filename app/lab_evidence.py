"""Conservative reconciliation of explicitly identified numeric lab observations."""
from collections import defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation
import re


def _test(label: str, code: str = "") -> str:
    normalized = " ".join(re.findall(r"[a-z0-9]+", label.lower()))
    if code == "4548-4" or normalized in {"hba1c", "a1c", "hemoglobin a1c hba1c",
                                           "hemoglobin a1c hemoglobin total in blood"}:
        return "HbA1c"
    return code or normalized


def _number(value: str) -> Decimal | None:
    try:
        number = Decimal(value)
        return number if number.is_finite() else None
    except InvalidOperation:
        return None


def reconcile(csv_sources: list[tuple[int, list[dict]]], pdf_sources: list[tuple[int, str]]) -> str:
    observations = defaultdict(lambda: defaultdict(set))
    lookup = defaultdict(set)
    labels = {}
    for source, rows in csv_sources:
        for row in rows:
            value = _number(row["VALUE"])
            if value is None or not row["UNITS"] or not row["ENCOUNTER"]:
                continue
            try:
                collection = date.fromisoformat(row["DATE"][:10])
            except ValueError:
                continue
            test = _test(row["DESCRIPTION"], row["CODE"])
            key = (row["PATIENT"], row["ENCOUNTER"], collection, test, row["UNITS"])
            lookup[(row["PATIENT"], row["ENCOUNTER"], collection,
                    _test(row["DESCRIPTION"]), row["UNITS"])].add(key)
            observations[key][value].add(source)
            labels[key] = "HbA1c" if test == "HbA1c" else row["DESCRIPTION"]

    compared = set()
    for source, text in pdf_sources:
        patient = re.search(r"Patient ID\s*:?\s*([\w-]+)", text, re.I)
        encounter = re.search(r"Encounter ID\s*:?\s*([\w-]+)", text, re.I)
        day = re.search(r"^(?:Collection date|Date)\s*:?\s*(\d{4}-\d{2}-\d{2})", text, re.I | re.M)
        if not (patient and encounter and day):
            continue
        try:
            collection = date.fromisoformat(day[1])
        except ValueError:
            continue
        for line in text.splitlines():
            match = re.fullmatch(r"\s*(.+?)(?:\s{2,}|:\s*)([+-]?\d+(?:\.\d+)?)\s+(\S+?)(?:\s+\(test code [\w-]+\))?\s*", line)
            if not match:
                continue
            name, result, unit = match.groups()
            keys = lookup.get((patient[1], encounter[1], collection, _test(name), unit), set())
            if len(keys) == 1:
                key, = keys
                value = Decimal(result)
                observations[key][value].add(source)
                compared.add(key)

    lines = []
    for key in sorted(compared, key=lambda item: (item[2], item[3], item[1])):
        values = observations[key]
        status = "CONFLICT" if len(values) > 1 else "Matching sources"
        entries = "; ".join(
            f"{number} {key[4]} " + " ".join(f"[{source}]" for source in sorted(sources))
            for number, sources in sorted(values.items())
        )
        lines.append(f"{key[2]} | {labels[key]} | {status} | {entries}")

    series = defaultdict(list)
    for (patient, encounter, collection, test, unit), values in observations.items():
        series[(patient, test, unit)].append((collection, encounter, values))
    for (patient, test, unit), results in sorted(series.items()):
        if len(results) < 2:
            continue
        results.sort(key=lambda item: (item[0], item[1]))
        first, last = results[0], results[-1]
        if first[0] == last[0] or len(first[2]) != 1 or len(last[2]) != 1:
            continue
        if sum(item[0] == first[0] for item in results) != 1 or sum(item[0] == last[0] for item in results) != 1:
            continue
        start, = first[2]
        end, = last[2]
        label = labels[(patient, first[1], first[0], test, unit)]
        start_sources = " ".join(f"[{source}]" for source in sorted(first[2][start]))
        end_sources = " ".join(f"[{source}]" for source in sorted(last[2][end]))
        lines.append(f"{label} | {first[0]}: {start} {unit} {start_sources} | "
                     f"{last[0]}: {end} {unit} {end_sources} | "
                     f"Change {end - start:+f} {'percentage points' if unit == '%' else unit}; "
                     f"{(last[0] - first[0]).days} days elapsed")
    return "\n".join(lines)
