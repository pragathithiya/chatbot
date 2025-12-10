# backend/app.py
from flask import Flask, jsonify, request, send_file
from flask_cors import CORS
import json, os, re
from datetime import datetime
from collections import Counter, defaultdict

app = Flask(__name__)
CORS(app)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_FILE = os.path.join(BASE_DIR, "consolidated_responses_202512081050.json")

def load_raw():
    if not os.path.exists(DATA_FILE):
        print("Warning: consolidated_responses_202512081050.json not found in backend folder.")
        return []
    with open(DATA_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)
    # try common wrappers
    if isinstance(data, dict):
        if "consolidated_responses" in data:
            return data["consolidated_responses"]
        if "items" in data:
            return data["items"]
        if "data" in data:
            return data["data"]
    if isinstance(data, list):
        return data
    return []

RAW = load_raw()

# -------------------
# Utility functions
# -------------------
def text_of(item):
    for k in ["consolidated_response", "response", "answer", "text"]:
        if k in item and item[k] not in (None, ""):
            return str(item[k])
    # fallback: join string fields
    parts = []
    for k, v in item.items():
        if isinstance(v, str) and v.strip():
            parts.append(v.strip())
    return " ".join(parts)

def module_of(item):
    for k in ["module", "category", "topic", "module_name"]:
        if k in item and item[k]:
            return str(item[k])
    uid = str(item.get("universal_question_id", "") or "")
    # simple heuristics
    m = re.search(r'(?i)(biodiversity|employee|it|complaint|performance|metrics)', uid)
    if m:
        return m.group(0)
    for k in ["question","title","question_text"]:
        if k in item and isinstance(item[k], str) and len(item[k]) < 80:
            return item[k]
    return None

def try_parse_date(item):
    # tries to find a date/timestamp in common keys and parse it
    for k in ["timestamp", "created_at", "date", "datetime", "submitted_at"]:
        if k in item and item[k]:
            v = item[k]
            # if it's a number (epoch)
            if isinstance(v, (int, float)):
                try:
                    return datetime.utcfromtimestamp(float(v))
                except:
                    pass
            if isinstance(v, str):
                # try ISO and common formats
                try:
                    # ISO friendly
                    return datetime.fromisoformat(v.replace("Z", "+00:00") if "Z" in v else v)
                except:
                    pass
                for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%b %d, %Y"):
                    try:
                        return datetime.strptime(v.split("+")[0], fmt)
                    except:
                        pass
    # fallback: try scanning entire item for date-like strings
    joined = " ".join([str(v) for v in item.values() if isinstance(v, str)])
    m = re.search(r'(\d{4}-\d{2}-\d{2})', joined)
    if m:
        try:
            return datetime.strptime(m.group(1), "%Y-%m-%d")
        except:
            pass
    return None

def bucket_time(dt, timeframe='monthly'):
    if not dt:
        return None
    if timeframe == "monthly":
        return dt.strftime("%Y-%m")
    if timeframe == "quarterly":
        q = (dt.month - 1) // 3 + 1
        return f"{dt.year}-Q{q}"
    return dt.strftime("%Y-%m")

def numeric_from_text(s):
    if s is None:
        return None
    m = re.search(r'[-+]?\d*\.?\d+', str(s))
    if m:
        try:
            return float(m.group(0))
        except:
            return None
    return None

# -------------------
# Endpoints
# -------------------

@app.route("/")
def home():
    return jsonify({"status": "ok", "endpoints": ["/api/insights/all", "/api/insights/summary", "/api/insights/chat"]})

@app.route("/api/insights/all", methods=["GET"])
def get_all():
    return jsonify({"count": len(RAW), "items": RAW})

@app.route("/api/insights/summary", methods=["GET"])
def summary():
    items = RAW
    qtype_counter = Counter()
    numeric_values = []
    text_values = []
    for it in items:
        qtype = it.get("question_type", "UNKNOWN")
        qtype_counter[qtype] += 1
        txt = text_of(it)
        num = numeric_from_text(txt)
        if num is not None:
            numeric_values.append(num)
        elif txt:
            text_values.append(txt)
    stats = {
        "total_questions": len(items),
        "question_type_counts": dict(qtype_counter),
        "numeric": None,
        "most_common_texts": Counter(text_values).most_common(10),
        "generated_at": datetime.utcnow().isoformat()+"Z"
    }
    if numeric_values:
        stats["numeric"] = {
            "count": len(numeric_values),
            "min": min(numeric_values),
            "max": max(numeric_values),
            "mean": sum(numeric_values)/len(numeric_values)
        }
    return jsonify(stats)

@app.route("/api/insights/search", methods=["GET"])
def search_query():
    q = request.args.get("q", "").strip().lower()
    if not q:
        return jsonify({"error": "missing q parameter"}), 400
    matched = []
    for it in RAW:
        if q in text_of(it).lower():
            matched.append(it)
    return jsonify({"query": q, "count": len(matched), "items": matched})

@app.route("/api/insights/question/<uid>", methods=["GET"])
def by_universal_uid(uid):
    matched = [it for it in RAW if str(it.get("universal_question_id",""))==uid or str(it.get("id",""))==uid]
    if not matched:
        return jsonify({"error":"no matching question", "uid": uid}), 404
    return jsonify({"count": len(matched), "items": matched})

@app.route("/api/insights/rawfile", methods=["GET"])
def download_rawfile():
    if not os.path.exists(DATA_FILE):
        return jsonify({"error": "data file missing"}), 404
    return send_file(DATA_FILE, mimetype="application/json", as_attachment=True, download_name="consolidated_responses.json")

@app.route("/api/insights/chat", methods=["GET"])
def chat_insight():
    """
    GET params:
      - q (required) text query
      - module (optional)
      - timeframe (optional): 'monthly' or 'quarterly'
    """
    q = request.args.get("q", "").strip()
    module = request.args.get("module", "").strip()
    timeframe = request.args.get("timeframe", "").strip().lower()
    if not q:
        return jsonify({"error": "missing q parameter"}), 400
    # 1) Candidate selection
    candidates = []
    if module:
        for it in RAW:
            m = module_of(it)
            if m and module.lower() in str(m).lower():
                candidates.append(it)
    if not candidates:
        # match by tokens within text
        tokens = [t for t in re.findall(r'\w+', q.lower()) if len(t)>2]
        for it in RAW:
            txt = text_of(it).lower()
            if any(tok in txt for tok in tokens):
                candidates.append(it)
    if not candidates:
        candidates = RAW[:]

    # 2) Time bucketing (if timeframe and timestamps exist)
    time_buckets = defaultdict(list)
    numeric_values = []
    for it in candidates:
        dt = try_parse_date(it)
        if timeframe and dt:
            b = bucket_time(dt, timeframe)
            if b:
                time_buckets[b].append(it)
        num = numeric_from_text(text_of(it))
        if num is not None:
            numeric_values.append(num)

    chart = None
    trend = "n/a"
    if timeframe and time_buckets:
        # sorted by chronological order
        def key_lbl(lbl):
            if "Q" in lbl:
                y, qnum = lbl.split("-Q")
                return (int(y), int(qnum))
            parts = lbl.split("-")
            return (int(parts[0]), int(parts[1]))
        items = sorted(time_buckets.items(), key=lambda kv: key_lbl(kv[0]))
        labels = [k for k,_ in items]
        values = [len(v) for _,v in items]
        chart = {"labels": labels, "values": values}
        if len(values) >= 2:
            if values[-1] > values[0] * 1.1:
                trend = "increasing"
            elif values[-1] < values[0] * 0.9:
                trend = "decreasing"
            else:
                trend = "stable"
    else:
        # categorical chart from common words in responses
        words = Counter()
        for t in [text_of(it).lower() for it in candidates]:
            for w in re.findall(r'\w+', t):
                if len(w) > 4 and not w.isnumeric():
                    words[w]+=1
        top = words.most_common(6)
        if top:
            chart = {"labels": [x for x,_ in top], "values": [v for _,v in top]}

    # 3) Compose answer
    parts = []
    parts.append(f"I analyzed {len(candidates)} records related to your question.")
    if module:
        parts.append(f"Module filter: {module}.")
    if timeframe and chart:
        parts.append(f"Using timeframe '{timeframe}', I created a chart with {len(chart['labels'])} buckets; trend: {trend}.")
    else:
        parts.append("No timeframe-based timestamps found or timeframe not requested; returning overall insights.")

    if numeric_values:
        parts.append(f"Numeric values found: count={len(numeric_values)}, min={min(numeric_values)}, max={max(numeric_values)}, mean={round(sum(numeric_values)/len(numeric_values),2)}.")

    text_counter = Counter([text_of(it) for it in candidates])
    most_common = text_counter.most_common(5)
    if most_common:
        parts.append("Top response samples: " + ", ".join([f"'{t[:60]}'({c})" for t,c in most_common]))

    parts.append("Tip: ask follow-ups like 'Show monthly trend for Biodiversity' or 'Explain the chart'.")

    answer = " ".join(parts)

    examples = []
    for it in candidates[:6]:
        examples.append({
            "id": it.get("id"),
            "uid": it.get("universal_question_id"),
            "module": module_of(it),
            "text": text_of(it)[:300]
        })

    return jsonify({
        "query": q,
        "module": module or None,
        "timeframe": timeframe or None,
        "answer": answer,
        "chart": chart,
        "chart_explanation": (f"Top bucket: {chart['labels'][chart['values'].index(max(chart['values']))]} (value={max(chart['values'])})" if chart and len(chart.get('values',[]))>0 else None),
        "metadata": {"matched_count": len(candidates), "examples": examples}
    })


if __name__ == "__main__":
    # Port can be changed as needed
    app.run(host="0.0.0.0", port=5001, debug=True)
# Full backend code will be provided in chat
