"""
Relay Partner Scoring — v1
--------------------------
Scores a list of software companies against the five partnership dimensions:
  1. ICP overlap      (Claude)
  2. Intent           (Claude)
  3. Strategic fit    (Claude)
  4. Reach            (manual input -- enrichment API or best estimate)
  5. Activation ease  (rules-based: partner page + company size)

Each dimension is scored 1-5. Total /25. Tier 1 >= 22, Tier 2 >= 17, Tier 3 < 17.

Usage:
  pip install anthropic
  export ANTHROPIC_API_KEY=your_key_here
  python score_partners.py

Output: partner-matrix.html  (open directly in any browser)
"""

import anthropic
import json
import time
import sys
from datetime import date

# ── Configuration ─────────────────────────────────────────────────────────────

MODEL = "claude-sonnet-4-6"

RELAY_CONTEXT = """
Relay is a business banking platform for small businesses that have outgrown basic banking.
The ideal Relay customer is an owner-operator who:
- Has payroll to run (W2 employees or contractors)
- Needs real-time cash flow visibility across multiple accounts (up to 20 checking accounts)
- Wants spend control via physical and virtual cards
- Uses accounting software like QuickBooks Online or Xero
- Has a bookkeeper or accountant managing their finances

Relay already integrates with: QuickBooks Online, Xero, Gusto, Plaid, and Yodlee.
Relay's four target verticals: home services, real estate investing, ecommerce,
and marketing agencies.
"""

# ── Partner seed list ─────────────────────────────────────────────────────────
# For each partner, provide:
#   name            — company name
#   description     — what the product does and who uses it (1–3 sentences)
#                     the more specific this is, the better the LLM scores
#   has_partner_pg  — True/False: does their website have a /partners or /integrations page?
#   employee_count  — approximate headcount (from LinkedIn or Crunchbase)
#   reach_score     — your manual estimate 1–5 of their SMB user base size
#                     1 = <5k users, 2 = 5–20k, 3 = 20–100k, 4 = 100k–1M, 5 = 1M+

PARTNERS = [
    {
        "name": "Jobber",
        "vertical": "Home Services",
        "description": (
            "Field service management software for home service businesses. "
            "Helps owners schedule jobs, dispatch crews, send invoices, and collect "
            "payments from customers. Primary users are small contractors and trades "
            "businesses (plumbing, HVAC, landscaping, cleaning)."
        ),
        "has_partner_pg": True,
        "employee_count": 400,
        "reach_score": 4,
    },
    {
        "name": "Housecall Pro",
        "vertical": "Home Services",
        "description": (
            "All-in-one software for home service companies. Covers scheduling, "
            "dispatching, invoicing, online booking, and customer communications. "
            "Targets small home service businesses with 1-20 employees."
        ),
        "has_partner_pg": True,
        "employee_count": 600,
        "reach_score": 4,
    },
    {
        "name": "ServiceTitan",
        "vertical": "Home Services",
        "description": (
            "Enterprise-grade field service management for larger home service "
            "companies. Handles scheduling, dispatch, marketing, payroll integrations, "
            "and financial reporting. Skews toward mid-market and larger SMBs."
        ),
        "has_partner_pg": True,
        "employee_count": 2500,
        "reach_score": 5,
    },
    {
        "name": "Stessa",
        "vertical": "Real Estate Investing",
        "description": (
            "Free financial management software for real estate investors. Tracks "
            "rental income and expenses, automates bookkeeping, and generates tax "
            "reports. Primary users are independent landlords with 1-20 properties."
        ),
        "has_partner_pg": True,
        "employee_count": 50,
        "reach_score": 4,
    },
    {
        "name": "Buildium",
        "vertical": "Real Estate Investing",
        "description": (
            "Property management software for residential property managers and "
            "landlords. Handles rent collection, maintenance requests, tenant "
            "screening, and accounting. Users range from individual landlords to "
            "small property management companies."
        ),
        "has_partner_pg": True,
        "employee_count": 300,
        "reach_score": 4,
    },
    {
        "name": "ShipStation",
        "vertical": "Ecommerce",
        "description": (
            "Multi-carrier shipping software for ecommerce businesses. Integrates "
            "with Shopify, Amazon, and other storefronts to automate label printing, "
            "order tracking, and fulfillment. Primary users are small-to-mid ecommerce "
            "sellers shipping 50-10,000 orders per month."
        ),
        "has_partner_pg": True,
        "employee_count": 500,
        "reach_score": 3,
    },
    {
        "name": "Shopify",
        "vertical": "Ecommerce",
        "description": (
            "The leading ecommerce platform for direct-to-consumer brands and "
            "small businesses. Merchants run online stores, manage inventory, process "
            "payments, and handle fulfillment through Shopify. Has millions of active "
            "merchants globally across all sizes."
        ),
        "has_partner_pg": True,
        "employee_count": 12000,
        "reach_score": 5,
    },
    {
        "name": "GoHighLevel",
        "vertical": "Marketing Agencies",
        "description": (
            "All-in-one CRM, marketing automation, and client management platform "
            "built specifically for marketing agencies. Agencies use it to manage "
            "client campaigns, automate follow-ups, and build white-label tools "
            "for their own clients."
        ),
        "has_partner_pg": True,
        "employee_count": 400,
        "reach_score": 4,
    },
    {
        "name": "HubSpot",
        "vertical": "Marketing Agencies",
        "description": (
            "CRM, marketing, sales, and service platform used by businesses of all "
            "sizes. Has a large SMB user base on free and starter tiers. Covers "
            "email marketing, contact management, pipelines, and reporting."
        ),
        "has_partner_pg": True,
        "employee_count": 8000,
        "reach_score": 5,
    },
    {
        "name": "Klaviyo",
        "vertical": "Ecommerce",
        "description": (
            "Email and SMS marketing automation platform for ecommerce brands. "
            "Integrates tightly with Shopify. Primary users are DTC brands running "
            "promotional campaigns and automated customer journeys."
        ),
        "has_partner_pg": True,
        "employee_count": 1500,
        "reach_score": 4,
    },
]

# ── Scoring functions ─────────────────────────────────────────────────────────

def score_with_claude(client, partner_name, description):
    """
    Ask Claude to score three dimensions: ICP overlap, intent, and strategic fit.
    Returns a dict with scores and rationales, or None on failure.
    """

    prompt = f"""You are a partnerships analyst at Relay, a business banking platform.
You are evaluating software companies as potential referral partners.

About Relay's ideal customer:
{RELAY_CONTEXT}

Now evaluate this company:

Company: {partner_name}
Description: {description}

Score this company on exactly three dimensions. Each score must be an integer 1–5.
Return ONLY a valid JSON object — no preamble, no explanation outside the JSON.

Scoring rubrics:

icp_overlap (1–5):
  How closely does their customer base match Relay's ideal customer?
  5 = near-perfect overlap (small business owner-operators with payroll and cash flow needs)
  3 = partial overlap (serves SMBs but not the specific pain points Relay solves)
  1 = no meaningful overlap (enterprise, consumer, or very different business type)

intent (1–5):
  Does their product touch a moment where a banking or cash flow decision naturally occurs?
  5 = directly adjacent (getting paid by customers, paying suppliers, running payroll)
  3 = indirect (tracks expenses or manages operations but banking is not core)
  1 = no banking trigger (project management, marketing, communication tools)

strategic_fit (1–5):
  Would a Relay banking integration feel natural and sticky to their users?
  5 = obvious, hard to copy, deepens the product (e.g. bank feed sync, payment triggers)
  3 = plausible but not essential (useful but could be replaced by another fintech)
  1 = arbitrary (no clear reason this partnership would hold long-term)

Required JSON format:
{{
  "icp_overlap": {{
    "score": <integer 1-5>,
    "rationale": "<one sentence explaining the score>"
  }},
  "intent": {{
    "score": <integer 1-5>,
    "rationale": "<one sentence explaining the score>"
  }},
  "strategic_fit": {{
    "score": <integer 1-5>,
    "rationale": "<one sentence explaining the score>"
  }}
}}"""

    try:
        response = client.messages.create(
            model=MODEL,
            max_tokens=400,
            temperature=0,  # deterministic — same input always gives same output
            messages=[{"role": "user", "content": prompt}],
        )
        text = response.content[0].text.strip()

        # strip markdown code fences if present
        if text.startswith("```"):
            text = text.split("```")[1]
            if text.startswith("json"):
                text = text[4:]
            text = text.strip()

        return json.loads(text)

    except json.JSONDecodeError as e:
        print(f"  [!] JSON parse error for {partner_name}: {e}")
        print(f"      Raw response: {text[:200]}")
        return None
    except Exception as e:
        print(f"  [!] API error for {partner_name}: {e}")
        return None


def score_activation_ease(has_partner_pg, employee_count):
    """
    Rules-based score for how easy it is to actually get the partnership off the ground.
    Factors: public partner program + company size (smaller = more tractable).
    """
    if has_partner_pg and employee_count < 500:
        return 4  # partner program exists + right size to say yes
    elif has_partner_pg and employee_count < 2000:
        return 3  # partner program exists but larger org = slower
    elif has_partner_pg:
        return 2  # has a program but enterprise-scale — expect long cycle
    elif employee_count < 200:
        return 2  # no formal program but small enough to approach directly
    else:
        return 1  # no program, large org — high friction


def tier(total):
    if total >= 22:
        return 1
    elif total >= 17:
        return 2
    else:
        return 3


# ── HTML template ─────────────────────────────────────────────────────────────
# __PARTNERS_DATA__ is replaced at runtime with the scored JS array.
# __GENERATED_DATE__ is replaced with today's date.

HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Relay - Partner Prioritization Matrix</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=DM+Mono:wght@400;500&family=Instrument+Serif:ital@0;1&family=DM+Sans:wght@300;400;500&display=swap" rel="stylesheet">
<style>
  *, *::before, *::after { box-sizing: border-box; margin: 0; padding: 0; }
  :root {
    --ink: #1a1a18; --ink-2: #4a4a46; --ink-3: #8a8a84; --ink-4: #c4c4be;
    --paper: #f7f6f2; --paper-2: #eeede8; --paper-3: #e4e3dc;
    --accent: #1a6e4a; --accent-light: #e2f0ea;
    --accent-2: #1a4e8a; --accent-2-light: #e2ecf6;
    --warn: #8a5a1a; --warn-light: #f6eee2;
    --border: rgba(26,26,24,0.1); --border-2: rgba(26,26,24,0.18);
  }
  body { font-family: 'DM Sans', sans-serif; background: var(--paper); color: var(--ink); min-height: 100vh; font-size: 14px; line-height: 1.5; }
  header { padding: 40px 48px 28px; border-bottom: 1px solid var(--border); display: flex; align-items: flex-end; justify-content: space-between; gap: 24px; flex-wrap: wrap; }
  .header-left h1 { font-family: 'Instrument Serif', serif; font-size: 28px; font-weight: 400; letter-spacing: -0.3px; line-height: 1.1; margin-bottom: 4px; }
  .header-left h1 em { font-style: italic; color: var(--accent); }
  .header-left p { font-size: 13px; color: var(--ink-3); font-weight: 300; }
  .header-right { display: flex; gap: 6px; flex-wrap: wrap; align-items: center; }
  .filter-btn { font-family: 'DM Sans', sans-serif; font-size: 12px; font-weight: 400; padding: 6px 14px; border-radius: 20px; border: 1px solid var(--border-2); background: transparent; color: var(--ink-2); cursor: pointer; transition: all 0.15s; letter-spacing: 0.01em; }
  .filter-btn:hover { background: var(--paper-2); }
  .filter-btn.active { background: var(--ink); color: var(--paper); border-color: var(--ink); }
  .main { padding: 0 48px 48px; }
  .tier-section { margin-top: 36px; }
  .tier-heading { display: flex; align-items: center; gap: 12px; margin-bottom: 14px; padding-bottom: 10px; border-bottom: 1px solid var(--border); }
  .tier-pill { font-family: 'DM Mono', monospace; font-size: 11px; font-weight: 500; padding: 3px 10px; border-radius: 3px; letter-spacing: 0.05em; }
  .tier-1 .tier-pill { background: var(--accent-light); color: var(--accent); }
  .tier-2 .tier-pill { background: var(--accent-2-light); color: var(--accent-2); }
  .tier-3 .tier-pill { background: var(--paper-3); color: var(--ink-3); }
  .tier-heading span { font-size: 13px; color: var(--ink-3); font-weight: 300; }
  table { width: 100%; border-collapse: collapse; }
  thead th { font-family: 'DM Mono', monospace; font-size: 10px; font-weight: 500; letter-spacing: 0.07em; text-transform: uppercase; color: var(--ink-3); padding: 8px 12px; text-align: left; cursor: pointer; user-select: none; white-space: nowrap; background: var(--paper-2); border-bottom: 1px solid var(--border); }
  thead th:first-child { border-radius: 6px 0 0 6px; }
  thead th:last-child { border-radius: 0 6px 6px 0; }
  thead th:hover { color: var(--ink); }
  .sort-ind { opacity: 0.4; margin-left: 3px; font-size: 9px; }
  thead th.sorted .sort-ind { opacity: 1; color: var(--ink); }
  tbody tr { border-bottom: 1px solid var(--border); transition: background 0.1s; }
  tbody tr:hover { background: var(--paper-2); }
  tbody tr:last-child { border-bottom: none; }
  td { padding: 12px 12px; vertical-align: middle; }
  .partner-name { font-weight: 500; font-size: 13px; white-space: nowrap; }
  .vertical-tag { display: inline-block; font-size: 11px; padding: 2px 8px; border-radius: 3px; white-space: nowrap; font-weight: 400; margin-top: 2px; }
  .v-home { background: var(--accent-light); color: var(--accent); }
  .v-rei { background: var(--accent-2-light); color: var(--accent-2); }
  .v-ecom { background: var(--warn-light); color: var(--warn); }
  .v-agency { background: var(--paper-3); color: var(--ink-2); }
  .score-cell { white-space: nowrap; min-width: 80px; }
  .bar-wrap { display: flex; align-items: center; gap: 6px; }
  .bar-track { flex: 1; height: 4px; background: var(--paper-3); border-radius: 2px; overflow: hidden; min-width: 40px; }
  .bar-fill { height: 100%; border-radius: 2px; }
  .bar-num { font-family: 'DM Mono', monospace; font-size: 11px; color: var(--ink-3); min-width: 14px; text-align: right; }
  .total-num { font-family: 'DM Mono', monospace; font-size: 15px; font-weight: 500; }
  .total-denom { font-family: 'DM Mono', monospace; font-size: 11px; color: var(--ink-4); }
  .t1-total { color: var(--accent); }
  .t2-total { color: var(--accent-2); }
  .t3-total { color: var(--ink-3); }
  .rationale-cell { font-size: 12px; color: var(--ink-3); font-weight: 300; max-width: 260px; line-height: 1.4; }
  .legend { display: flex; gap: 20px; flex-wrap: wrap; padding: 20px 48px; border-top: 1px solid var(--border); margin-top: 12px; }
  .legend-item { display: flex; align-items: center; gap: 6px; font-size: 12px; color: var(--ink-3); }
  .legend-bar { width: 24px; height: 4px; border-radius: 2px; }
  .note { font-size: 11px; color: var(--ink-4); margin-left: auto; font-weight: 300; }
  @media (max-width: 700px) {
    header, .main, .legend { padding-left: 20px; padding-right: 20px; }
    header { flex-direction: column; align-items: flex-start; }
    .score-cell { min-width: 60px; }
    .rationale-cell { display: none; }
  }
</style>
</head>
<body>

<header>
  <div class="header-left">
    <h1>Partner <em>prioritization</em> matrix</h1>
    <p>Relay &mdash; scored by Claude API &mdash; generated __GENERATED_DATE__</p>
  </div>
  <div class="header-right" id="filters">
    <button class="filter-btn active" data-v="all">All verticals</button>
    <button class="filter-btn" data-v="Home Services">Home services</button>
    <button class="filter-btn" data-v="Real Estate Investing">Real estate</button>
    <button class="filter-btn" data-v="Ecommerce">Ecommerce</button>
    <button class="filter-btn" data-v="Marketing Agencies">Agencies</button>
  </div>
</header>

<div class="main" id="main"></div>

<div class="legend">
  <div class="legend-item"><div class="legend-bar" style="background:#1a6e4a"></div>ICP overlap</div>
  <div class="legend-item"><div class="legend-bar" style="background:#1a4e8a"></div>Intent</div>
  <div class="legend-item"><div class="legend-bar" style="background:#8a5a1a"></div>Reach</div>
  <div class="legend-item"><div class="legend-bar" style="background:#6a3a8a"></div>Activation ease</div>
  <div class="legend-item"><div class="legend-bar" style="background:#2a7a7a"></div>Strategic fit</div>
  <span class="note">Each dimension scored 1-5 &middot; ICP overlap, intent, and strategic fit scored by Claude API &middot; QBO, Xero, Gusto already integrated</span>
</div>

<script>
const partners = __PARTNERS_DATA__;

partners.forEach(p => {
  p.total = p.icp + p.intent + p.reach + p.ease + p.fit;
  p.tier = p.total >= 22 ? 1 : p.total >= 17 ? 2 : 3;
});

const vClass = {
  "Home Services":"v-home",
  "Real Estate Investing":"v-rei",
  "Ecommerce":"v-ecom",
  "Marketing Agencies":"v-agency"
};
const vShort = {
  "Home Services":"Home services",
  "Real Estate Investing":"Real estate",
  "Ecommerce":"Ecommerce",
  "Marketing Agencies":"Agency"
};
const barColors = {icp:"#1a6e4a",intent:"#1a4e8a",reach:"#8a5a1a",ease:"#6a3a8a",fit:"#2a7a7a"};
const tierLabels = {1:"Tier 1 - start here",2:"Tier 2 - next wave",3:"Tier 3 - longer term"};
const tierDesc = {
  1:"High ICP overlap, clear banking intent, achievable deal",
  2:"Strong fit but longer timeline or lower tractability",
  3:"Worth monitoring; ecosystem or fit gaps"
};

let currentFilter = "all";
let sortCol = "total";
let sortAsc = false;

function bar(val, col) {
  return '<div class="bar-wrap"><div class="bar-track"><div class="bar-fill" style="width:' + (val*20) + '%;background:' + barColors[col] + '"></div></div><span class="bar-num">' + val + '</span></div>';
}

function render() {
  let data = currentFilter === "all" ? [...partners] : partners.filter(p => p.vertical === currentFilter);
  data.sort((a,b) => {
    let av = a[sortCol], bv = b[sortCol];
    if (typeof av === 'string') return sortAsc ? av.localeCompare(bv) : bv.localeCompare(av);
    return sortAsc ? av - bv : bv - av;
  });

  const tiers = [1,2,3].filter(t => data.some(p => p.tier === t));
  const main = document.getElementById('main');

  const cols = [
    {key:'name',label:'Partner'},
    {key:'vertical',label:'Vertical'},
    {key:'icp',label:'ICP overlap'},
    {key:'intent',label:'Intent'},
    {key:'reach',label:'Reach'},
    {key:'ease',label:'Activation'},
    {key:'fit',label:'Strat. fit'},
    {key:'total',label:'Total'},
    {key:'_rat',label:'Why (fit)'},
  ];

  const thead = '<thead><tr>' + cols.map(c => {
    if (c.key === '_rat') return '<th>' + c.label + '</th>';
    const sorted = sortCol === c.key ? 'sorted' : '';
    const arrow = sortCol === c.key ? (sortAsc ? '&uarr;' : '&darr;') : '&updownarrow;';
    return '<th data-col="' + c.key + '" class="' + sorted + '">' + c.label + '<span class="sort-ind">' + arrow + '</span></th>';
  }).join('') + '</tr></thead>';

  let html = '';
  tiers.forEach(t => {
    const rows = data.filter(p => p.tier === t);
    const totalClass = t===1?'t1-total':t===2?'t2-total':'t3-total';
    html += '<div class="tier-section tier-' + t + '">' +
      '<div class="tier-heading">' +
        '<span class="tier-pill">T' + t + '</span>' +
        '<span>' + tierLabels[t] + '</span>' +
        '<span style="color:var(--ink-4);font-size:12px;margin-left:4px">- ' + tierDesc[t] + '</span>' +
      '</div>' +
      '<table>' + thead + '<tbody>' +
      rows.map(p =>
        '<tr>' +
        '<td><div class="partner-name">' + p.name + '</div></td>' +
        '<td><span class="vertical-tag ' + (vClass[p.vertical]||'') + '">' + (vShort[p.vertical]||p.vertical) + '</span></td>' +
        '<td class="score-cell">' + bar(p.icp,'icp') + '</td>' +
        '<td class="score-cell">' + bar(p.intent,'intent') + '</td>' +
        '<td class="score-cell">' + bar(p.reach,'reach') + '</td>' +
        '<td class="score-cell">' + bar(p.ease,'ease') + '</td>' +
        '<td class="score-cell">' + bar(p.fit,'fit') + '</td>' +
        '<td><span class="total-num ' + totalClass + '">' + p.total + '</span><span class="total-denom">/25</span></td>' +
        '<td class="rationale-cell">' + (p.fit_rationale||'') + '</td>' +
        '</tr>'
      ).join('') +
      '</tbody></table></div>';
  });

  main.innerHTML = html;

  main.querySelectorAll('th[data-col]').forEach(th => {
    th.addEventListener('click', () => {
      const col = th.dataset.col;
      if (sortCol === col) { sortAsc = !sortAsc; } else { sortCol = col; sortAsc = false; }
      render();
    });
  });
}

document.getElementById('filters').addEventListener('click', e => {
  const btn = e.target.closest('.filter-btn');
  if (!btn) return;
  currentFilter = btn.dataset.v;
  document.querySelectorAll('.filter-btn').forEach(b => b.classList.remove('active'));
  btn.classList.add('active');
  render();
});

render();
</script>
</body>
</html>"""


# ── HTML builder ──────────────────────────────────────────────────────────────

def build_html(results):
    """Serialise scored results into the HTML template."""
    js_rows = []
    for r in results:
        row = (
            '{name:' + json.dumps(r["name"]) + ','
            'vertical:' + json.dumps(r["vertical"]) + ','
            'icp:' + str(r["icp_overlap"]) + ','
            'intent:' + str(r["intent"]) + ','
            'reach:' + str(r["reach"]) + ','
            'ease:' + str(r["activation_ease"]) + ','
            'fit:' + str(r["strategic_fit"]) + ','
            'icp_rationale:' + json.dumps(r["icp_rationale"]) + ','
            'intent_rationale:' + json.dumps(r["intent_rationale"]) + ','
            'fit_rationale:' + json.dumps(r["fit_rationale"]) + '}'
        )
        js_rows.append(row)

    partners_data = '[\n  ' + ',\n  '.join(js_rows) + '\n]'
    generated = date.today().strftime('%B %-d, %Y')

    html = HTML_TEMPLATE.replace('__PARTNERS_DATA__', partners_data)
    html = html.replace('__GENERATED_DATE__', generated)
    return html


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    client = anthropic.Anthropic()  # reads ANTHROPIC_API_KEY from env

    results = []
    total = len(PARTNERS)

    print(f"\nScoring {total} partners against Relay's partnership rubric...\n")
    print(f"{'Partner':<20} {'ICP':>4} {'Intent':>7} {'Reach':>6} {'Ease':>5} {'Fit':>4} {'Total':>6} {'Tier':>5}")
    print("-" * 60)

    for i, p in enumerate(PARTNERS, 1):
        print(f"[{i}/{total}] {p['name']}...", end=" ", flush=True)

        llm = score_with_claude(client, p["name"], p["description"])

        if llm is None:
            print("API failed -- using neutral fallback scores")
            llm = {
                "icp_overlap":   {"score": 3, "rationale": "Score unavailable -- API error"},
                "intent":        {"score": 3, "rationale": "Score unavailable -- API error"},
                "strategic_fit": {"score": 3, "rationale": "Score unavailable -- API error"},
            }

        ease  = score_activation_ease(p["has_partner_pg"], p["employee_count"])
        reach = p["reach_score"]

        icp    = llm["icp_overlap"]["score"]
        intent = llm["intent"]["score"]
        fit    = llm["strategic_fit"]["score"]
        total_score = icp + intent + reach + ease + fit
        t = tier(total_score)

        print(f"done  {icp:>4} {intent:>7} {reach:>6} {ease:>5} {fit:>4} {total_score:>6} {t:>5}")

        results.append({
            "name":             p["name"],
            "vertical":         p.get("vertical", ""),
            "icp_overlap":      icp,
            "icp_rationale":    llm["icp_overlap"]["rationale"],
            "intent":           intent,
            "intent_rationale": llm["intent"]["rationale"],
            "reach":            reach,
            "activation_ease":  ease,
            "strategic_fit":    fit,
            "fit_rationale":    llm["strategic_fit"]["rationale"],
            "total":            total_score,
            "tier":             t,
        })

        if i < total:
            time.sleep(0.5)

    results.sort(key=lambda x: x["total"], reverse=True)

    output_file = "partner-matrix.html"
    with open(output_file, "w", encoding="utf-8") as f:
        f.write(build_html(results))

    print(f"\n{'-' * 60}")
    print(f"Done. Open {output_file} in any browser.\n")

    t1 = [r for r in results if r["tier"] == 1]
    t2 = [r for r in results if r["tier"] == 2]
    t3 = [r for r in results if r["tier"] == 3]

    print(f"Tier 1 (>=22) -- start here:  {', '.join(r['name'] for r in t1) or 'none'}")
    print(f"Tier 2 (17-21) -- next wave:  {', '.join(r['name'] for r in t2) or 'none'}")
    print(f"Tier 3 (<17) -- longer term:  {', '.join(r['name'] for r in t3) or 'none'}")
    print()


if __name__ == "__main__":
    main()
