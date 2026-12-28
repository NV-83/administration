#!/usr/bin/env python3
import base64
import csv
import json
import mimetypes
import os
import re
import shutil
import subprocess
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Dict, List, Tuple

CSV_INPUT_PATH = "data/uren.csv"
BASE_FACTURATIE_DIR = "data/facturatie"
LOGO_CANDIDATES = [
    "assets/logo.png",
    "assets/logo.svg",
    "assets/logo.jpg",
    "assets/logo.jpeg",
]

LEVERANCIER = {
    "naam": "NV-83 BV",
    "adres": "Wilgenlaan 16",
    "postcode_stad": "2290 Vorselaar",
    "postcode_stad_be": "B-2290 Vorselaar",
    "land": "België",
    "btw": "BE1043.701.093",
    "tel": "+32479850618",
    "email": "nick.vermeulen@mailfence.com",
    "iban": "BE31 7350 7877 0755",
    "bic": "KREDBEBB",
}

KLANTEN_MAPPING = {
    "vivid": {
        "naam": "Vivid Resourcing",
        "adres": "Old Bailey 10",
        "postcode_stad": "EC4M 7NG Londen",
        "land": "Verenigd Koninkrijk",
    },
    "waso": {
        "naam": "Vivid Resourcing",
        "adres": "Old Bailey 10",
        "postcode_stad": "EC4M 7NG Londen",
        "land": "Verenigd Koninkrijk",
    },
}


def load_logo_html(max_height: int = 70, max_width: int = 220, compact: bool = False) -> str:
    """Zoekt het logo in assets/ en zet het om naar een ingebedde Base64-afbeelding."""
    for path in LOGO_CANDIDATES:
        if os.path.exists(path):
            mime_type, _ = mimetypes.guess_type(path)
            if not mime_type:
                mime_type = "image/png"
            with open(path, "rb") as img_file:
                encoded = base64.b64encode(img_file.read()).decode("utf-8")
            margin_style = "margin-bottom: 4px; display: block;" if compact else ""
            return (
                f'<img src="data:{mime_type};base64,{encoded}" '
                f'alt="{LEVERANCIER["naam"]}" '
                f'style="max-height: {max_height}px; max-width: {max_width}px; object-fit: contain; {margin_style}">'
            )

    if compact:
        return f'<strong style="font-size: 12px; color: #0f172a; display: block; margin-bottom: 2px;">{LEVERANCIER["naam"]}</strong>'
    return f'<h2 style="margin: 0; font-size: 22px; color: #0f172a;">{LEVERANCIER["naam"]}</h2>'


def parse_environment() -> Tuple[str, Dict[str, str], float, bool, float, int, str, str, str]:
    """Leest configuratie uit omgevingsvariabelen."""
    klant_key = os.environ.get("KLANT_NAAM", "waso").strip().lower()
    klant_info = KLANTEN_MAPPING.get(
        klant_key,
        {
            "naam": klant_key.upper(),
            "adres": "",
            "postcode_stad": "",
            "land": "",
        },
    )
    dagtarief = float(os.environ.get("DAG_TARIEF", "650.0"))

    btw_toepassen_raw = os.environ.get("BTW_TOEPASSEN", "false").strip().lower()
    btw_toepassen = btw_toepassen_raw in ("true", "1", "ja", "yes")
    btw_pct = float(os.environ.get("BTW_TARIEF", "21")) if btw_toepassen else 0.0
    btw_vermelding = os.environ.get("BTW_VERMELDING", "Btw niet van toepassing.").strip()

    termijn_raw = os.environ.get("BETALINGSTERMIJN_DAGEN", "30").strip()
    betalingstermijn_dagen = int(termijn_raw) if termijn_raw.isdigit() else 30

    target_month = os.environ.get("TARGET_MONTH", "").strip()
    manual_factuur_nr = os.environ.get("MANUAL_FACTUUR_NR", "").strip()
    return (
        klant_key,
        klant_info,
        dagtarief,
        btw_toepassen,
        btw_pct,
        betalingstermijn_dagen,
        btw_vermelding,
        target_month,
        manual_factuur_nr,
    )


def determine_target_month(target_month_override: str) -> str:
    """Bepaalt de doelmaand (JJJJ-MM). Standaard de voorgaande kalendermaand."""
    if target_month_override:
        return target_month_override

    vandaag = datetime.now().date()
    eerste_van_nu = vandaag.replace(day=1)
    jaar = eerste_van_nu.year if eerste_van_nu.month > 1 else eerste_van_nu.year - 1
    maand = eerste_van_nu.month - 1 if eerste_van_nu.month > 1 else 12
    return f"{jaar}-{maand:02d}"


def calculate_invoice_dates(month_prefix: str, betalingstermijn_dagen: int) -> Tuple[str, str]:
    """
    Berekent de factuurdatum (altijd de 1e van de maand volgend op de gepresteerde maand)
    en de vervaldatum (factuurdatum + betalingstermijn in dagen).
    """
    jaar, maand = map(int, month_prefix.split("-"))
    if maand == 12:
        factuur_dt = date(jaar + 1, 1, 1)
    else:
        factuur_dt = date(jaar, maand + 1, 1)

    verval_dt = factuur_dt + timedelta(days=betalingstermijn_dagen)
    return factuur_dt.strftime("%d-%m-%Y"), verval_dt.strftime("%d-%m-%Y")


def get_next_invoice_number(klant_key: str, manual_nr: str = "") -> str:
    """Bepaalt het volgende volgnummer met 3 cijfers (bijv. '001', '002')."""
    if manual_nr:
        return f"{int(manual_nr):03d}" if manual_nr.isdigit() else manual_nr

    klant_dir = os.path.join(BASE_FACTURATIE_DIR, klant_key)
    if not os.path.exists(klant_dir):
        return "001"

    found_numbers = []
    pattern = re.compile(r"factuur_(\d+)(?:_NV-83)?\.(html|json|csv|pdf)$")

    for _, _, files in os.walk(klant_dir):
        for f in files:
            match = pattern.search(f)
            if match:
                found_numbers.append(int(match.group(1)))

    if not found_numbers:
        return "001"

    next_val = max(found_numbers) + 1
    return f"{next_val:03d}"


def load_monthly_records(csv_path: str, month_prefix: str) -> List[Dict[str, str]]:
    """Laadt de registraties voor de gevraagde maand uit de centrale CSV."""
    if not os.path.exists(csv_path):
        return []

    records = []
    with open(csv_path, mode="r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            if row.get("datum") and row["datum"].startswith(month_prefix):
                records.append(row)
    return records


def calculate_days_and_financials(
    records: List[Dict[str, str]], dagtarief: float, btw_pct: float
) -> Tuple[List[Dict], Dict]:
    """
    Groepeert per unieke gewerkte kalenderdag en berekent het bedrag
    op basis van Volledige dag (1.0 x dagtarief) of Halve dag (0.5 x dagtarief).
    """
    days_dict: Dict[str, Dict] = {}

    for r in records:
        d = r.get("datum")
        if not d:
            continue

        type_dag = r.get("type_dag", "Volledige dag").strip()
        if type_dag not in ["Volledige dag", "Halve dag"]:
            type_dag = "Volledige dag"

        factor = 0.5 if type_dag == "Halve dag" else 1.0
        bedrag = round(dagtarief * factor, 2)

        if d not in days_dict:
            days_dict[d] = {
                "datum": d,
                "status": type_dag,
                "factor": factor,
                "bedrag": bedrag,
            }
        elif type_dag == "Volledige dag" and days_dict[d]["status"] == "Halve dag":
            days_dict[d]["status"] = "Volledige dag"
            days_dict[d]["factor"] = 1.0
            days_dict[d]["bedrag"] = round(dagtarief, 2)

    sorted_days = sorted(days_dict.values(), key=lambda x: x["datum"])
    totaal_mandagen = sum(d["factor"] for d in sorted_days)

    subtotaal = round(sum(d["bedrag"] for d in sorted_days), 2)
    btw_bedrag = round(subtotaal * (btw_pct / 100.0), 2)
    totaal_incl = round(subtotaal + btw_bedrag, 2)

    financials = {
        "aantal_dagen": totaal_mandagen,
        "aantal_dagen_str": f"{totaal_mandagen:g}",
        "subtotaal": subtotaal,
        "btw_bedrag": btw_bedrag,
        "totaal_incl": totaal_incl,
    }

    return sorted_days, financials


def export_csv(filepath: str, billed_days: List[Dict]) -> None:
    """Exporteert het dagoverzicht naar CSV."""
    fieldnames = ["datum", "status", "factor", "bedrag"]
    with open(filepath, mode="w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for d in billed_days:
            writer.writerow({
                "datum": d["datum"],
                "status": d["status"],
                "factor": f"{d['factor']:g}",
                "bedrag": f"{d['bedrag']:.2f}",
            })


def export_json(filepath: str, metadata: dict, financials: dict, billed_days: List[dict]) -> None:
    """Exporteert factuurmetadata naar JSON."""
    payload = {
        "metadata": metadata,
        "financieel": financials,
        "gefactureerde_dagen": billed_days,
    }
    with open(filepath, mode="w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)


def export_html(filepath: str, metadata: dict, financials: dict, billed_days: List[dict]) -> None:
    """Genereert de A4 factuurspecificatie met logo, factuur- en vervaldatum, optionele btw en 3-koloms footer."""
    logo_header_html = load_logo_html(max_height=70, max_width=220, compact=False)
    logo_footer_html = load_logo_html(max_height=26, max_width=120, compact=True)
    lev = metadata["leverancier"]
    klant = metadata["klant"]
    btw_toepassen = metadata["btw_toepassen"]
    btw_pct_str = f"{metadata['btw_pct']:g}%"

    table_rows = []
    for d in billed_days:
        dt = datetime.strptime(d["datum"], "%Y-%m-%d")
        datum_volledig = dt.strftime("%d-%m-%Y")
        badge_class = "badge-half" if d["status"] == "Halve dag" else "badge-full"

        table_rows.append(f"""
        <tr>
          <td style="font-weight: 500;">{datum_volledig}</td>
          <td><span class="badge {badge_class}">{d['status']}</span></td>
          <td style="text-align: right;">€ {d['bedrag']:,.2f}</td>
        </tr>
        """)

    klant_adres_html = "<br>".join(
        line for line in [klant.get("adres"), klant.get("postcode_stad"), klant.get("land")] if line
    )

    if btw_toepassen:
        btw_meta_html = f"<span><strong>Btw-tarief:</strong> {btw_pct_str}</span>"
        totals_rows_html = f"""
              <tr>
                <td>Subtotaal ({financials['aantal_dagen_str']} dagen excl. btw):</td>
                <td style="text-align: right;">€ {financials['subtotaal']:,.2f}</td>
              </tr>
              <tr>
                <td>Btw ({btw_pct_str}):</td>
                <td style="text-align: right;">€ {financials['btw_bedrag']:,.2f}</td>
              </tr>
              <tr class="grand-total">
                <td>Totaal incl. btw:</td>
                <td style="text-align: right;">€ {financials['totaal_incl']:,.2f}</td>
              </tr>
        """
        btw_note_html = ""
    else:
        btw_meta_html = "<span><strong>Btw:</strong> Niet van toepassing</span>"
        totals_rows_html = f"""
              <tr>
                <td>Subtotaal ({financials['aantal_dagen_str']} dagen):</td>
                <td style="text-align: right;">€ {financials['subtotaal']:,.2f}</td>
              </tr>
              <tr>
                <td>Btw:</td>
                <td style="text-align: right;">€ 0.00</td>
              </tr>
              <tr class="grand-total">
                <td>Totaal te betalen:</td>
                <td style="text-align: right;">€ {financials['totaal_incl']:,.2f}</td>
              </tr>
        """
        btw_vermelding = metadata.get("btw_vermelding", "")
        btw_note_html = (
            f'<br><span style="color: #64748b;">{btw_vermelding}</span>' if btw_vermelding else ""
        )

    html_content = f"""<!DOCTYPE html>
<html lang="nl">
<head>
<meta charset="utf-8">
<title>Factuur {metadata['referentie']} - {klant['naam']}</title>
<style>
  * {{
    box-sizing: border-box;
  }}
  @page {{
    size: A4;
    margin: 12mm;
  }}
  body {{
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    margin: 35px;
    color: #0f172a;
  }}
  .page-wrapper {{
    width: 100%;
    border-collapse: collapse;
    border: none;
  }}
  .page-wrapper > tbody > tr > td,
  .page-wrapper > tfoot > tr > td {{
    border: none;
    padding: 0;
  }}
  .top-header {{
    display: flex;
    justify-content: space-between;
    align-items: flex-start;
    border-bottom: 2px solid #0f172a;
    padding-bottom: 18px;
    margin-bottom: 25px;
  }}
  .top-header h1 {{
    margin: 0;
    font-size: 24px;
    color: #0f172a;
  }}
  .address-grid {{
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 30px;
    margin-bottom: 25px;
  }}
  .address-card {{
    background: #f8fafc;
    border: 1px solid #e2e8f0;
    border-radius: 8px;
    padding: 16px 20px;
    font-size: 14px;
    line-height: 1.5;
  }}
  .address-card h3 {{
    margin: 0 0 8px 0;
    font-size: 12px;
    color: #64748b;
    text-transform: uppercase;
    letter-spacing: 0.6px;
  }}
  .meta-bar {{
    display: flex;
    justify-content: space-between;
    background: #f1f5f9;
    border-radius: 6px;
    padding: 12px 18px;
    margin-bottom: 22px;
    font-size: 14px;
  }}
  table.items-table {{
    width: 65%;
    min-width: 420px;
    border-collapse: collapse;
    margin-top: 10px;
    font-size: 14px;
  }}
  table.items-table th,
  table.items-table td {{
    border: 1px solid #cbd5e1;
    padding: 9px 14px;
    text-align: left;
  }}
  table.items-table th {{
    background: #f1f5f9;
    color: #0f172a;
    font-weight: 600;
  }}
  .badge {{
    padding: 3px 9px;
    border-radius: 4px;
    font-weight: 500;
    font-size: 13px;
  }}
  .badge-full {{
    background: #e0f2fe;
    color: #0369a1;
  }}
  .badge-half {{
    background: #fef3c7;
    color: #b45309;
  }}
  .totals {{
    margin-top: 20px;
    width: 65%;
    min-width: 420px;
    page-break-inside: avoid;
  }}
  .totals table {{
    width: 100%;
    border-collapse: collapse;
    border: none;
    font-size: 14px;
  }}
  .totals td {{
    border: none;
    padding: 6px 14px;
  }}
  .grand-total {{
    font-weight: bold;
    font-size: 16px;
    border-top: 2px solid #0f172a !important;
    color: #0f172a;
  }}
  .payment-note {{
    margin-top: 26px;
    padding: 14px 18px;
    background: #f8fafc;
    border-left: 3px solid #0f172a;
    border-radius: 4px;
    font-size: 13px;
    line-height: 1.55;
    color: #334155;
    page-break-inside: avoid;
  }}
  .footer-spacer {{
    height: 85px;
  }}
  .page-footer {{
    margin-top: 40px;
    font-size: 11.5px;
    line-height: 1.45;
    color: #475569;
    background: #ffffff;
  }}
  .footer-line {{
    height: 1px;
    background-color: #cbd5e1;
    width: 100%;
    margin-bottom: 12px;
  }}
  .footer-grid {{
    display: grid;
    grid-template-columns: 1fr 1.15fr 1.15fr;
    gap: 16px;
  }}
  .page-footer strong {{
    color: #0f172a;
  }}
  .footer-col-right {{
    text-align: right;
  }}
  @media print {{
    body {{
      margin: 0;
    }}
    .page-footer {{
      position: fixed;
      bottom: 0;
      left: 0;
      right: 0;
      margin-top: 0;
      padding-bottom: 2px;
    }}
  }}
</style>
</head>
<body>
  <table class="page-wrapper">
    <tbody>
      <tr>
        <td>
          <div class="top-header">
            <div>
              <h1>Prestatiestaat & Factuur</h1>
              <p style="margin: 6px 0 0 0; color: #475569; font-size: 14px;">Factuurnummer: <strong>{metadata['referentie']}</strong></p>
              <p style="margin: 2px 0 0 0; color: #475569; font-size: 13px;">Factuurdatum: <strong>{metadata['factuurdatum']}</strong></p>
              <p style="margin: 2px 0 0 0; color: #475569; font-size: 13px;">Vervaldatum: <strong>{metadata['vervaldatum']}</strong> ({metadata['betalingstermijn_dagen']} dagen)</p>
              <p style="margin: 2px 0 0 0; color: #64748b; font-size: 13px;">Prestatieperiode: {metadata['periode']}</p>
            </div>
            <div style="text-align: right;">
              {logo_header_html}
            </div>
          </div>

          <div class="address-grid">
            <div class="address-card">
              <h3>Leverancier</h3>
              <strong>{lev['naam']}</strong><br>
              {lev['adres']}<br>
              {lev['postcode_stad']}<br>
              {lev['land']}<br>
              <span style="color: #475569;">BTW: {lev['btw']}</span>
            </div>
            <div class="address-card">
              <h3>Klant</h3>
              <strong>{klant['naam']}</strong><br>
              {klant_adres_html}
            </div>
          </div>

          <div class="meta-bar">
            <span><strong>Totaal gepresteerd:</strong> {financials['aantal_dagen_str']} dagen</span>
            <span><strong>Dagtarief:</strong> € {metadata['dagtarief']:,.2f}</span>
            {btw_meta_html}
          </div>

          <table class="items-table">
            <thead>
              <tr>
                <th style="width: 34%;">Datum</th>
                <th style="width: 36%;">Status</th>
                <th style="width: 30%; text-align: right;">Bedrag</th>
              </tr>
            </thead>
            <tbody>
              {"".join(table_rows)}
            </tbody>
          </table>

          <div class="totals">
            <table>
              {totals_rows_html}
            </table>
          </div>

          <div class="payment-note">
            <strong>Betalingsvoorwaarden:</strong> Gelieve het totaalbedrag van <strong>€ {financials['totaal_incl']:,.2f}</strong> te voldoen binnen <strong>{metadata['betalingstermijn_dagen']} dagen</strong> (uiterlijk op <strong>{metadata['vervaldatum']}</strong>) op rekeningnummer <strong>{lev['iban']}</strong> (BIC: <strong>{lev['bic']}</strong>) met vermelding van <strong>{metadata['referentie']}</strong>.{btw_note_html}
          </div>
        </td>
      </tr>
    </tbody>
    <tfoot>
      <tr>
        <td>
          <div class="footer-spacer"></div>
        </td>
      </tr>
    </tfoot>
  </table>

  <footer class="page-footer">
    <div class="footer-line"></div>
    <div class="footer-grid">
      <div>
        {logo_footer_html}
        {lev['adres']}<br>
        {lev['postcode_stad_be']}
      </div>
      <div>
        <strong>Tel</strong> {lev['tel']}<br>
        <strong>E-mail</strong> {lev['email']}
      </div>
      <div class="footer-col-right">
        <strong>BTW</strong> {lev['btw']}<br>
        <strong>IBAN</strong> {lev['iban']}<br>
        <strong>Swift/BIC</strong> {lev['bic']}
      </div>
    </div>
  </footer>
</body>
</html>
"""
    with open(filepath, mode="w", encoding="utf-8") as f:
        f.write(html_content)


def export_pdf(html_filepath: str, pdf_filepath: str) -> bool:
    """Converteert het HTML-bestand naar PDF via headless Chrome/Chromium."""
    chrome_bin = (
        shutil.which("google-chrome")
        or shutil.which("chromium")
        or shutil.which("chromium-browser")
    )
    if not chrome_bin:
        print("Waarschuwing: Chrome/Chromium niet gevonden, PDF-export overgeslagen.")
        return False

    html_uri = Path(html_filepath).resolve().as_uri()
    pdf_abs = str(Path(pdf_filepath).resolve())

    cmd = [
        chrome_bin,
        "--headless",
        "--no-sandbox",
        "--disable-gpu",
        "--no-pdf-header-footer",
        f"--print-to-pdf={pdf_abs}",
        html_uri,
    ]

    try:
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except subprocess.CalledProcessError as e:
        print(f"Fout bij PDF-generatie: {e}")
        return False


def emit_github_outputs(
    metadata: dict, financials: dict, output_dir: str, billed_days: List[dict], pdf_created: bool
) -> None:
    """Rapporteert naar de GitHub Actions Summary."""
    lines_summary = []
    for d in billed_days:
        dt = datetime.strptime(d["datum"], "%Y-%m-%d")
        lines_summary.append(f"- **{dt.strftime('%d-%m-%Y')}:** {d['status']} (€ {d['bedrag']:,.2f})")

    base_filename = f"factuur_{metadata['factuur_nr']}_NV-83"
    bestanden = [
        f"- `{base_filename}.html`",
        f"- `{base_filename}.json`",
        f"- `{base_filename}.csv`",
    ]
    if pdf_created:
        bestanden.insert(0, f"- `{base_filename}.pdf`")

    if metadata["btw_toepassen"]:
        totaal_regel = (
            f"- **Subtotaal:** € {financials['subtotaal']:,.2f} | "
            f"**Btw ({metadata['btw_pct']:g}%):** € {financials['btw_bedrag']:,.2f} | "
            f"**Totaal incl. btw:** € {financials['totaal_incl']:,.2f}"
        )
    else:
        totaal_regel = (
            f"- **Totaal te betalen:** € {financials['totaal_incl']:,.2f} *(btw niet van toepassing)*"
        )

    summary_md = f"""# Factuurdossier Gegenereerd: {metadata['klant']['naam']} ({metadata['periode']})

- **Factuurnummer:** `{metadata['referentie']}`
- **Factuurdatum:** `{metadata['factuurdatum']}` | **Vervaldatum:** `{metadata['vervaldatum']}` ({metadata['betalingstermijn_dagen']} dagen)
- **Locatie in repo:** `{output_dir}/`
- **Totaal gepresteerd:** {financials['aantal_dagen_str']} dagen (dagtarief € {metadata['dagtarief']:,.2f})
{totaal_regel}

### Overzicht dagen:
{chr(10).join(lines_summary)}

**Aangemaakte bestanden:**
{chr(10).join(bestanden)}
"""
    if "GITHUB_STEP_SUMMARY" in os.environ:
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(summary_md)

    if "GITHUB_OUTPUT" in os.environ:
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as f:
            f.write(f"klant={metadata['klant_key']}\n")
            f.write(f"factuur_nr={metadata['factuur_nr']}\n")
            f.write(f"periode={metadata['periode']}\n")
            f.write(f"output_dir={output_dir}\n")


def main() -> None:
    (
        klant_key,
        klant_info,
        dagtarief,
        btw_toepassen,
        btw_pct,
        betalingstermijn_dagen,
        btw_vermelding,
        target_month_env,
        manual_nr,
    ) = parse_environment()

    month_prefix = determine_target_month(target_month_env)
    records = load_monthly_records(CSV_INPUT_PATH, month_prefix)

    # Fallback bij testen indien doelmaand leeg is
    if not records and not target_month_env:
        current_month = datetime.now().strftime("%Y-%m")
        records = load_monthly_records(CSV_INPUT_PATH, current_month)
        if records:
            month_prefix = current_month

    factuur_nr = get_next_invoice_number(klant_key, manual_nr)
    jaar_str, maand_str = month_prefix.split("-")
    folder_periode = f"{maand_str}-{jaar_str}"
    referentie = f"NV83-{jaar_str}-{factuur_nr}"
    factuurdatum, vervaldatum = calculate_invoice_dates(month_prefix, betalingstermijn_dagen)

    output_dir = os.path.join(BASE_FACTURATIE_DIR, klant_key, folder_periode)
    os.makedirs(output_dir, exist_ok=True)

    billed_days, financials = calculate_days_and_financials(records, dagtarief, btw_pct)

    metadata = {
        "klant_key": klant_key,
        "leverancier": LEVERANCIER,
        "klant": klant_info,
        "periode": folder_periode,
        "factuur_nr": factuur_nr,
        "referentie": referentie,
        "factuurdatum": factuurdatum,
        "vervaldatum": vervaldatum,
        "betalingstermijn_dagen": betalingstermijn_dagen,
        "dagtarief": dagtarief,
        "btw_toepassen": btw_toepassen,
        "btw_pct": btw_pct,
        "btw_vermelding": btw_vermelding if not btw_toepassen else "",
        "datum_gegenereerd": datetime.now().isoformat(),
    }

    base_path = os.path.join(output_dir, f"factuur_{factuur_nr}_NV-83")
    export_csv(f"{base_path}.csv", billed_days)
    export_json(f"{base_path}.json", metadata, financials, billed_days)
    export_html(f"{base_path}.html", metadata, financials, billed_days)
    pdf_created = export_pdf(f"{base_path}.html", f"{base_path}.pdf")

    emit_github_outputs(metadata, financials, output_dir, billed_days, pdf_created)
    print(
        f"Factuur {referentie} ({klant_info['naam']}, datum {factuurdatum}, "
        f"vervaldatum {vervaldatum}, btw={btw_toepassen}) succesvol aangemaakt."
    )


if __name__ == "__main__":
    main()
