"""Invented eForms award notice files for the tender tests (TENDER-714)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence


def notice_xml(
    organisations: Mapping[str, tuple[str, str]],
    parties: Mapping[str, Sequence[str]],
    tenders: Mapping[str, tuple[str, str]],
    contracts: Sequence[Sequence[str]],
) -> bytes:
    """Build a notice: id -> (name, company id); party -> members; tender -> (party, lot)."""
    out = [
        '<ContractAwardNotice xmlns="urn:x:notice" xmlns:cac="urn:x:cac" xmlns:cbc="urn:x:cbc"'
        ' xmlns:efac="urn:x:efac"><efac:NoticeResult>'
    ]
    for tender, (party, lot) in tenders.items():
        out.append(
            f"<efac:LotTender><cbc:ID>{tender}</cbc:ID>"
            f"<efac:TenderingParty><cbc:ID>{party}</cbc:ID></efac:TenderingParty>"
            f"<efac:TenderLot><cbc:ID>{lot}</cbc:ID></efac:TenderLot></efac:LotTender>"
        )
    for number, signed in enumerate(contracts, 1):
        refs = "".join(f"<efac:LotTender><cbc:ID>{t}</cbc:ID></efac:LotTender>" for t in signed)
        out.append(
            f"<efac:SettledContract><cbc:ID>CON-{number}</cbc:ID>{refs}</efac:SettledContract>"
        )
    for party, members in parties.items():
        refs = "".join(f"<efac:Tenderer><cbc:ID>{m}</cbc:ID></efac:Tenderer>" for m in members)
        out.append(f"<efac:TenderingParty><cbc:ID>{party}</cbc:ID>{refs}</efac:TenderingParty>")
    out.append("</efac:NoticeResult><efac:Organizations>")
    for org, (name, company_id) in organisations.items():
        out.append(
            "<efac:Organization><efac:Company>"
            f"<cac:PartyIdentification><cbc:ID>{org}</cbc:ID></cac:PartyIdentification>"
            f"<cac:PartyName><cbc:Name>{name}</cbc:Name></cac:PartyName>"
            f"<cac:PartyLegalEntity><cbc:CompanyID>{company_id}</cbc:CompanyID>"
            "</cac:PartyLegalEntity></efac:Company></efac:Organization>"
        )
    out.append("</efac:Organizations></ContractAwardNotice>")
    return "".join(out).encode()
