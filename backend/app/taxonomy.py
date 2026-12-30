"""Keyword taxonomies for topics and banking functions, and domain abbreviations."""

from __future__ import annotations

import re
from collections import Counter

TOPICS: dict[str, list[str]] = {
    "KYC & AML": [
        "kyc",
        "know your customer",
        "customer due diligence",
        "cdd",
        "money laundering",
        "aml",
        "pmla",
        "beneficial owner",
        "officially valid document",
        "v-cip",
        "politically exposed",
        "suspicious transaction",
        "fiu-ind",
        "ckycr",
        "aadhaar",
        "walk-in customer",
    ],
    "Customer Protection": [
        "ombudsman",
        "complaint",
        "grievance",
        "customer service",
        "unauthorised electronic",
        "compensation",
        "zero liability",
        "limited liability",
        "deficiency in service",
        "locker",
        "nomination",
        "deceased",
        "minimum balance",
    ],
    "Digital Lending": [
        "digital lending",
        "lending service provider",
        "lsp",
        "digital lending app",
        "dla",
        "key fact statement",
        "default loss guarantee",
        "cooling-off",
        "annual percentage rate",
    ],
    "Payments": [
        "payment system",
        "payment aggregator",
        "prepaid payment",
        "ppi",
        "upi",
        "neft",
        "rtgs",
        "card-on-file",
        "tokenisation",
        "e-mandate",
        "authentication",
        "positive pay",
        "merchant",
        "turnaround time",
        "failed transaction",
    ],
    "Cards": ["credit card", "debit card", "card-issuer", "card issuer", "cardholder", "co-branded"],
    "IT & Cyber Security": [
        "information technology",
        "cyber",
        "information security",
        "outsourcing of it",
        "business continuity",
        "disaster recovery",
        "vapt",
        "digital banking channel",
        "cloud",
        "incident",
        "information systems audit",
    ],
    "Fraud Risk": ["fraud", "early warning signal", "red flagged", "staff accountability"],
    "Credit & Lending": [
        "loan",
        "borrower",
        "advances",
        "penal charge",
        "floating interest",
        "emi",
        "credit information",
        "gold",
        "collateral",
        "non-performing",
        "wilful defaulter",
        "property document",
    ],
    "Deposits & Accounts": [
        "deposit",
        "savings",
        "inoperative account",
        "unclaimed",
        "term deposit",
        "bsbd",
        "interest rate on deposit",
    ],
    "Prudential & Risk": [
        "capital adequacy",
        "liquidity",
        "exposure",
        "provisioning",
        "basel",
        "cash reserve",
        "slr",
        "investment portfolio",
        "climate",
    ],
}

FUNCTIONS: dict[str, list[str]] = {
    "Customer Onboarding & KYC Operations": [
        "kyc",
        "cdd",
        "due diligence",
        "onboarding",
        "officially valid document",
        "beneficial owner",
        "v-cip",
        "identification",
    ],
    "Compliance & AML Monitoring": [
        "principal officer",
        "designated director",
        "suspicious transaction",
        "fiu-ind",
        "pmla",
        "sanctions",
        "compliance",
    ],
    "Customer Service & Grievance Redress": [
        "complaint",
        "grievance",
        "ombudsman",
        "customer service",
        "nodal officer",
        "compensation",
        "acknowledg",
    ],
    "Retail & Digital Lending": [
        "loan",
        "borrower",
        "lending",
        "key fact statement",
        "lsp",
        "disburs",
        "repayment",
        "recovery",
    ],
    "Payments & Cards Operations": [
        "payment",
        "card",
        "upi",
        "merchant",
        "settlement",
        "wallet",
        "ppi",
        "transaction",
    ],
    "Information Technology & Security": [
        "information technology",
        "cyber",
        "security",
        "data",
        "system",
        "software",
        "app",
        "server",
    ],
    "Fraud Risk Management": ["fraud", "early warning", "red flag", "staff accountability", "police"],
    "Internal Audit": ["audit", "inspection", "concurrent audit"],
    "Board & Governance": ["board", "committee", "senior management", "policy approved", "governance"],
    "Legal & Documentation": ["agreement", "contract", "legal", "show cause", "notice", "document"],
    "Finance & Regulatory Reporting": [
        "report to",
        "return",
        "reserve bank within",
        "provision",
        "interest rate",
        "charges",
        "crilc",
    ],
}

SYNONYMS: dict[str, str] = {
    "kyc": "know your customer",
    "aml": "anti money laundering",
    "cdd": "customer due diligence",
    "edd": "enhanced due diligence",
    "ovd": "officially valid document",
    "pep": "politically exposed person",
    "v-cip": "video based customer identification process",
    "vcip": "video based customer identification process v-cip",
    "video kyc": "video based customer identification process v-cip",
    "kfs": "key fact statement",
    "apr": "annual percentage rate",
    "lsp": "lending service provider",
    "dla": "digital lending app",
    "dlg": "default loss guarantee",
    "fldg": "default loss guarantee",
    "ppi": "prepaid payment instrument",
    "tat": "turn around time",
    "str": "suspicious transaction report",
    "ctr": "cash transaction report",
    "ews": "early warning signals",
    "rfa": "red flagged account",
    "bcp": "business continuity plan",
    "dr": "disaster recovery",
    "npa": "non performing asset",
    "emi": "equated monthly instalment",
    "fd": "term deposit",
    "nbfc": "non banking financial company",
    "re": "regulated entity",
    "2fa": "additional factor of authentication",
    "afa": "additional factor of authentication",
}


def _count(text: str, term: str) -> int:
    # Prefix match on word start so "complaint" also counts "complaints".
    return len(re.findall(rf"(?<![a-z0-9]){re.escape(term)}", text))


def score_labels(text: str, table: dict[str, list[str]]) -> Counter[str]:
    lowered = text.lower()
    return Counter(
        {label: n for label, terms in table.items() if (n := sum(_count(lowered, t) for t in terms))}
    )


def classify_topic(title: str, body: str) -> str:
    scores = score_labels(title, TOPICS)
    for label in scores:
        scores[label] *= 25
    scores.update(score_labels(body[:20000], TOPICS))
    return scores.most_common(1)[0][0] if scores else "Other"


def impacted_functions(text: str, limit: int = 3) -> list[str]:
    return [label for label, _ in score_labels(text, FUNCTIONS).most_common(limit)]


def expand_abbreviations(query: str) -> str:
    lowered = query.lower()
    extra = [
        full
        for short, full in SYNONYMS.items()
        if re.search(rf"(?<![\w-]){re.escape(short)}(?![\w-])", lowered)
        and full not in lowered
        # "re" and "str" are also ordinary words, so require capitals for the short ones.
        and (len(short) > 3 or short in {"kyc", "aml"} or re.search(rf"\b{short.upper()}s?\b", query))
    ]
    return f"{query} ({'; '.join(extra)})" if extra else query
