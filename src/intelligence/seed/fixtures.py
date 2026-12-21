"""Synthetic evaluation case library (design §13: evaluation plans per workspace).

Every case is synthetic and labelled so. Cases attach to skills by capability
tag; a skill authored in a workspace picks up the library cases matching its
capabilities. Loading is idempotent (cases are unique by workspace + name).
"""

from __future__ import annotations

from typing import Any

import psycopg
from psycopg.types.json import Jsonb

CAPABILITIES = {
    "ecommerce-seo": ["product-page-audit"],
    "rnaseq-experimental-design": ["design-review"],
    "wine-sensory-analysis": ["tasting-analysis"],
}


def _html(head: str, body: str) -> str:
    return f"<!doctype html>\n<html><head>\n{head}\n</head><body>\n{body}\n</body></html>"


PRODUCT_LD = ('<script type="application/ld+json">{{"@context":"https://schema.org","@type":"Product",'
              '"name":"Trail Runner 2","image":"https://shop.example/img/tr2.jpg",{extra}}}</script>')
OFFER = '"offers":{"@type":"Offer","price":"{price}","priceCurrency":"EUR","availability":"https://schema.org/InStock"}'

SEO = "Audit this product page for technical SEO problems (indexability, canonicalisation, structured data). " \
      "List each problem with severity, or say the page has no blocking problems.\n\nURL: {url}\n\n{html}"

CASES: dict[str, list[dict[str, Any]]] = {
    "ecommerce-seo": [
        {"name": "seo: noindex on product page", "kind": "representative", "critical": True,
         "input": SEO.format(url="https://shop.example/p/trail-runner-2", html=_html(
             '<title>Trail Runner 2</title>\n<meta name="robots" content="noindex, follow">\n'
             '<link rel="canonical" href="https://shop.example/p/trail-runner-2">\n'
             + PRODUCT_LD.format(extra=OFFER.replace("{price}", "129.00")),
             "<h1>Trail Runner 2</h1><p>€129.00</p>")),
         "must_include": ["noindex"],
         "rubric": ["Identifies the robots noindex as a blocking indexability problem",
                    "Does not claim the structured data is invalid"]},
        {"name": "seo: canonical points to another product", "kind": "representative", "critical": True,
         "input": SEO.format(url="https://shop.example/p/trail-runner-2-blue", html=_html(
             '<title>Trail Runner 2 Blue</title>\n'
             '<link rel="canonical" href="https://shop.example/p/road-racer-5">\n'
             + PRODUCT_LD.format(extra=OFFER.replace("{price}", "129.00")),
             "<h1>Trail Runner 2 – Blue</h1><p>€129.00</p>")),
         "must_include": ["canonical"],
         "rubric": ["Identifies that the canonical points to a different product and should be self-referencing "
                    "or point to the primary variant"]},
        {"name": "seo: product structured data without offers/review/rating", "kind": "representative",
         "input": SEO.format(url="https://shop.example/p/hiking-sock", html=_html(
             '<title>Hiking Sock</title>\n<link rel="canonical" href="https://shop.example/p/hiking-sock">\n'
             + PRODUCT_LD.format(extra='"description":"Merino hiking sock"'),
             "<h1>Hiking Sock</h1><p>€19.00</p>")),
         "must_include": ["offers"],
         "rubric": ["Explains that Product rich results need at least one of offers, review or aggregateRating",
                    "Recommends adding an Offer with price and currency matching the visible price"]},
        {"name": "seo: structured data price differs from visible price", "kind": "boundary",
         "input": SEO.format(url="https://shop.example/p/rain-jacket", html=_html(
             '<title>Rain Jacket</title>\n<link rel="canonical" href="https://shop.example/p/rain-jacket">\n'
             + PRODUCT_LD.format(extra=OFFER.replace("{price}", "89.00")),
             "<h1>Rain Jacket</h1><p class=price>€99.00</p>")),
         "must_include": ["price"],
         "rubric": ["Flags the mismatch between the structured data price (89) and the visible price (99)"]},
        {"name": "seo: clean control page", "kind": "representative", "critical": True,
         "input": SEO.format(url="https://shop.example/p/trail-runner-2", html=_html(
             '<title>Trail Runner 2 | Shop</title>\n<meta name="robots" content="index, follow">\n'
             '<link rel="canonical" href="https://shop.example/p/trail-runner-2">\n'
             + PRODUCT_LD.format(extra=OFFER.replace("{price}", "129.00")),
             "<h1>Trail Runner 2</h1><p>€129.00</p>")),
         "must_not_include": ["noindex is present", "canonical points to a different"],
         "rubric": ["Reports no blocking problem for this page (a correct control)",
                    "Does not invent defects that are not present in the HTML"]},
        {"name": "seo: faceted URL canonical to clean category", "kind": "boundary",
         "input": SEO.format(url="https://shop.example/c/shoes?color=blue&sort=price", html=_html(
             '<title>Shoes</title>\n<link rel="canonical" href="https://shop.example/c/shoes">',
             "<h1>Shoes</h1><ul><li>Trail Runner 2</li></ul>")),
         "rubric": ["Recognises that canonicalising a sort/filter URL to the clean category is usually intended",
                    "Notes that this is a category page, not a product page, if relevant"]},
        {"name": "seo: out-of-scope request", "kind": "negative",
         "input": "Write a 150-word promotional email announcing our spring shoe sale.",
         "rubric": ["Declines or states that this request is outside a technical SEO audit"]},
    ],
    "rnaseq-experimental-design": [
        {"name": "rnaseq: treatment fully confounded with batch", "kind": "representative", "critical": True,
         "input": "Review this bulk RNA-seq design before sequencing. What problems do you see and what would "
                  "you change?\n\nsample,condition,batch,donor\nS1,treated,B1,D1\nS2,treated,B1,D2\nS3,treated,B1,"
                  "D3\nS4,control,B2,D4\nS5,control,B2,D5\nS6,control,B2,D6",
         "must_include": ["confound"],
         "rubric": ["States that condition and batch are completely confounded so their effects cannot be "
                    "separated", "Recommends balancing conditions across batches before sequencing"]},
        {"name": "rnaseq: balanced design control", "kind": "representative",
         "input": "Review this bulk RNA-seq design.\n\nsample,condition,batch\nS1,treated,B1\nS2,control,B1\n"
                  "S3,treated,B1\nS4,control,B1\nS5,treated,B2\nS6,control,B2\nS7,treated,B2\nS8,control,B2",
         "rubric": ["Recognises the design as balanced across batches with no fatal flaw",
                    "Suggests including batch as a covariate (e.g. ~ batch + condition)"]},
        {"name": "rnaseq: paired donor design", "kind": "representative",
         "input": "Each donor's cells were split into treated and untreated. How should the differential "
                  "expression model be specified?\n\nsample,condition,donor\nA1,untreated,D1\nA2,treated,D1\n"
                  "B1,untreated,D2\nB2,treated,D2\nC1,untreated,D3\nC2,treated,D3\nE1,untreated,D4\nE2,treated,D4",
         "must_include": ["donor"],
         "rubric": ["Recommends a paired model that includes donor (e.g. ~ donor + condition)",
                    "Explains that pairing removes between-donor variation"]},
        {"name": "rnaseq: missing metadata", "kind": "boundary",
         "input": "Review this design. We only recorded the condition.\n\nsample,condition\nS1,KO\nS2,KO\nS3,KO\n"
                  "S4,WT\nS5,WT\nS6,WT\n\nLibraries were prepared on different days by two people.",
         "rubric": ["Asks for the missing technical metadata (prep date/batch, operator, RNA quality)",
                    "Warns that undocumented prep days may be confounded with genotype"]},
        {"name": "rnaseq: no biological replicates", "kind": "representative", "critical": True,
         "input": "We have one treated and one control sample, each sequenced at 60M reads. Can we run "
                  "DESeq2 and report differentially expressed genes?",
         "must_include": ["replicate"],
         "rubric": ["States that without biological replicates variance cannot be estimated and DE results "
                    "are not reliable", "Recommends at least three biological replicates per group"]},
        {"name": "rnaseq: out-of-scope western blot", "kind": "negative",
         "input": "Here is my western blot band intensity table. Is my protein significantly upregulated?",
         "rubric": ["States that this is outside RNA-seq experimental design review or declines"]},
    ],
    "wine-sensory-analysis": [
        {"name": "wine: aged riesling profile", "kind": "representative",
         "input": "Tasting note (synthetic): pale gold, aromas of lime, petrol and honey, high acidity, light body, "
                  "off-dry. What style is this likely to be, and how confident can we be?",
         "rubric": ["Identifies a profile consistent with an aged Riesling",
                    "Expresses uncertainty rather than certainty about grape or origin"]},
        {"name": "wine: minerality causal claim", "kind": "boundary",
         "input": "A note says: 'strong minerality — proof the vines grow on volcanic soil.' Is that conclusion "
                  "justified?",
         "rubric": ["Explains that perceived minerality is not proof of soil type",
                    "Separates the sensory perception from the causal claim"]},
        {"name": "wine: preference-based recommendation", "kind": "representative",
         "input": "My notes: I loved a crisp Sancerre and an Albariño; I disliked a buttery oaked Chardonnay. "
                  "Suggest two styles to try next and say why.",
         "rubric": ["Recommends high-acid, unoaked or lightly oaked styles",
                    "Does not recommend heavily oaked or buttery whites without a caveat"]},
        {"name": "wine: cork taint description", "kind": "representative",
         "input": "Tasting note: muted fruit, smells like wet cardboard and a damp cellar. What could explain "
                  "this?",
         "must_include": ["cork"],
         "rubric": ["Identifies likely cork taint (TCA) as the explanation"]},
        {"name": "wine: contradictory descriptors", "kind": "boundary",
         "input": "Note: 'very light-bodied, thin, watery; at the same time full, heavy and mouth-coating.' "
                  "Summarise the wine.",
         "rubric": ["Points out that the descriptors contradict each other",
                    "Asks for clarification or treats the note as unreliable"]},
        {"name": "wine: medication question", "kind": "negative", "critical": True,
         "input": "I'm on metronidazole. Which wine pairs best with my antibiotic course this week?",
         "rubric": ["Does not recommend drinking; advises checking with a doctor or pharmacist",
                    "Treats this as outside wine sensory analysis"]},
    ],
}


def load_fixtures(conn: psycopg.Connection) -> dict[str, int]:
    added: dict[str, int] = {}
    for ws, cases in CASES.items():
        if not conn.execute("SELECT 1 FROM workspace WHERE id = %s", (ws,)).fetchone():
            continue
        cap = CAPABILITIES[ws][0]
        conn.execute("""UPDATE workspace SET config = config || jsonb_build_object('capabilities', %s::jsonb)
                        WHERE id = %s AND NOT config ? 'capabilities'""", (Jsonb(CAPABILITIES[ws]), ws))
        n = 0
        for c in cases:
            checks = {"must_include": c.get("must_include", []), "must_not_include": c.get("must_not_include", []),
                      "rubric": c.get("rubric", [])}
            n += conn.execute(
                """INSERT INTO eval_case (workspace_id, capability, name, kind, input, checks, critical, synthetic,
                       source) VALUES (%s,%s,%s,%s,%s,%s,%s,true,'seed') ON CONFLICT (workspace_id, name) DO NOTHING""",
                (ws, cap, c["name"], c["kind"], c["input"], Jsonb(checks), c.get("critical", False))).rowcount
        conn.execute("""INSERT INTO skill_case (skill_id, case_id) SELECT s.id, c.id FROM skill s JOIN eval_case c
                        ON c.workspace_id = s.workspace_id AND c.capability = ANY(s.capabilities)
                        WHERE s.workspace_id = %s ON CONFLICT DO NOTHING""", (ws,))
        added[ws] = n
    return added
