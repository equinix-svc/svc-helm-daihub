"""RAG service: embeds in-process (fastembed ONNX) and stores in Qdrant. One collection per knowledge base.

In the cluster only (no login of its own):
  POST /retrieve {"query": str, "top_k": int, "kb": str, "owner": str}   -> chunks for the LiteLLM rag_augment guardrail
  POST /ingest   {"bucket": "rag-docs", "prefix": "", "kb": "shared"}    -> chunk + embed every .txt / .md object of the S3 store

Behind the chat page (nginx maps /chat/api/kb/ here; the user is the X-WebAuth-User header set by the browser login):
  GET  /kb/list                       knowledge bases, what this user may write
  GET  /kb/docs?kb=                   documents of a knowledge base
  POST /kb/upload {"kb","name","text"}
  POST /kb/delete {"kb","name"}
  POST /kb/search {"kb","query","top_k"}

Rights: everyone with a login reads every knowledge base except other people's "mine". Only the users in RAG_ADMINS write
the shared and industry bases. "mine" is private to its owner and its documents expire after MINE_TTL_HOURS.
An upload is refused when LLM Guard flags a passage as prompt injection, or cannot be asked.
"""
import os
import re
import threading
import time
import uuid

import boto3
from botocore.config import Config
import httpx
from fastapi import FastAPI, HTTPException, Request, Response
from fastembed import TextEmbedding

QDRANT_URL = os.environ.get("QDRANT_URL", "http://qdrant:6333")
SHARED_COLLECTION = os.environ.get("QDRANT_COLLECTION", "knowledge-base")
GUARD_URL = os.environ.get("LLM_GUARD_URL", "http://llm-guard:8000")
ADMINS = {a.strip().lower() for a in os.environ.get("RAG_ADMINS", "").split(",") if a.strip()}
READONLY = {a.strip().lower() for a in os.environ.get("RAG_READONLY", "").split(",") if a.strip()}   # logins that never write
MODEL = os.environ.get("EMBED_MODEL", "BAAI/bge-small-en-v1.5")
DIM = 384
CHUNK_CHARS = 1800
MAX_FILE_CHARS = int(os.environ.get("RAG_MAX_FILE_CHARS", "200000"))
MINE_MAX_DOCS = int(os.environ.get("RAG_MINE_MAX_DOCS", "20"))
MINE_TTL = int(float(os.environ.get("RAG_MINE_TTL_HOURS", "24")) * 3600)

# id -> (label, Qdrant collection)
KBS = {
    "shared": ("shared", SHARED_COLLECTION),
    "network-media": ("Network & Media", "kb-network-media"),
    "fsi": ("Banking & Insurance", "kb-fsi"),
    "hightech": ("High Tech", "kb-hightech"),
    "public": ("Public Service", "kb-public"),
    "mine": ("My documents", "kb-mine"),
}

app = FastAPI()
embedder = TextEmbedding(MODEL)
write_lock = threading.Lock()       # one replica: keeps the document count and replace-by-name consistent


def embed(texts: list[str]) -> list[list[float]]:
    return [v.tolist() for v in embedder.embed(texts)]


def s3():
    return boto3.client(
        "s3", endpoint_url=os.environ["S3_ENDPOINT"],
        aws_access_key_id=os.environ["S3_ACCESS_KEY"], aws_secret_access_key=os.environ["S3_SECRET_KEY"],
        region_name="us-east-1", config=Config(s3={"addressing_style": "path"}),
    )


def kb_of(name) -> str:
    kb = name or "shared"
    if kb not in KBS:
        raise HTTPException(400, f"unknown knowledge base: {str(kb)[:40]}")
    return kb


def collection(kb: str) -> str:
    return KBS[kb][1]


def ensure_collection(client: httpx.Client, kb: str) -> None:
    url = f"{QDRANT_URL}/collections/{collection(kb)}"
    if client.get(url).status_code == 200:
        return
    client.put(url, json={"vectors": {"size": DIM, "distance": "Cosine"}}).raise_for_status()


def scope(kb: str, owner: str, name: str | None = None) -> dict:
    """Qdrant filter. In "mine" it always restricts to the owner and hides expired passages."""
    must = []
    if kb == "mine":
        must.append({"key": "owner", "match": {"value": owner}})
        must.append({"key": "expires", "range": {"gt": int(time.time())}})
    if name is not None:
        must.append({"key": "source", "match": {"value": name}})
    return {"must": must} if must else {}


def search(kb: str, owner: str, query: str, top_k: int) -> list[dict]:
    if not query or (kb == "mine" and not owner):
        return []
    body = {"vector": embed([query])[0], "limit": max(1, min(top_k, 10)), "with_payload": True}
    if scope(kb, owner):
        body["filter"] = scope(kb, owner)
    with httpx.Client(timeout=10) as client:
        r = client.post(f"{QDRANT_URL}/collections/{collection(kb)}/points/search", json=body)
        if r.status_code == 404:  # collection not created yet: nothing ingested
            return []
        r.raise_for_status()
    return [{"text": p["payload"]["text"], "source": p["payload"].get("source", "?"), "score": round(float(p["score"]), 3)}
            for p in r.json().get("result", []) if p.get("payload", {}).get("text")]


def documents(client: httpx.Client, kb: str, owner: str) -> list[dict]:
    found, offset = {}, None
    while True:
        body = {"limit": 256, "with_vector": False, "with_payload": ["source", "added", "expires", "by"]}
        if scope(kb, owner):
            body["filter"] = scope(kb, owner)
        if offset is not None:
            body["offset"] = offset
        r = client.post(f"{QDRANT_URL}/collections/{collection(kb)}/points/scroll", json=body)
        if r.status_code == 404:
            return []
        r.raise_for_status()
        result = r.json()["result"]
        for p in result["points"]:
            pl = p.get("payload") or {}
            d = found.setdefault(pl.get("source", "?"), {"name": pl.get("source", "?"), "chunks": 0,
                                 "added": pl.get("added"), "expires": pl.get("expires"), "by": pl.get("by")})
            d["chunks"] += 1
        offset = result.get("next_page_offset")
        if offset is None:
            return sorted(found.values(), key=lambda d: d["name"].lower())


def document_text(client: httpx.Client, kb: str, owner: str, name: str) -> str | None:
    """The text of one document, rebuilt from its passages in order (the same rights as the list: "mine" is the owner's only)."""
    parts, offset = [], None
    while True:
        body = {"limit": 256, "with_vector": False, "with_payload": ["text", "chunk"], "filter": scope(kb, owner, name)}
        if offset is not None:
            body["offset"] = offset
        r = client.post(f"{QDRANT_URL}/collections/{collection(kb)}/points/scroll", json=body)
        if r.status_code == 404:
            return None
        r.raise_for_status()
        result = r.json()["result"]
        parts += [(p["payload"].get("chunk", 0), p["payload"].get("text", "")) for p in result["points"] if p.get("payload")]
        offset = result.get("next_page_offset")
        if offset is None:
            return "\n\n".join(t for _, t in sorted(parts, key=lambda x: x[0])) if parts else None


def delete_points(client: httpx.Client, kb: str, flt: dict) -> None:
    r = client.post(f"{QDRANT_URL}/collections/{collection(kb)}/points/delete?wait=true", json={"filter": flt})
    if r.status_code != 404:
        r.raise_for_status()


def store(client: httpx.Client, kb: str, owner: str, name: str, parts: list[str], extra: dict) -> None:
    """Replaces the document of that name."""
    ensure_collection(client, kb)
    flt = {"must": [{"key": "source", "match": {"value": name}}]}
    if kb == "mine":
        flt["must"].append({"key": "owner", "match": {"value": owner}})
    delete_points(client, kb, flt)
    points = [{"id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"{kb}/{owner if kb == 'mine' else ''}/{name}#{i}")), "vector": v,
               "payload": {"text": t, "source": name, "chunk": i, **extra}}
              for i, (t, v) in enumerate(zip(parts, embed(parts)))]
    for i in range(0, len(points), 64):
        client.put(f"{QDRANT_URL}/collections/{collection(kb)}/points?wait=true",
                   json={"points": points[i:i + 64]}).raise_for_status()


def chunks_of(text: str) -> list[str]:
    out, cur = [], ""
    for para in text.split("\n\n"):
        while len(para) > CHUNK_CHARS:                    # a very long paragraph is cut, preferably at a space
            cut = para.rfind(" ", CHUNK_CHARS // 2, CHUNK_CHARS)
            cut = cut if cut > 0 else CHUNK_CHARS
            if cur.strip():
                out.append(cur.strip())
                cur = ""
            out.append(para[:cut].strip())
            para = para[cut:]
        if cur and len(cur) + len(para) > CHUNK_CHARS:
            out.append(cur.strip())
            cur = ""
        cur += para + "\n\n"
    if cur.strip():
        out.append(cur.strip())
    return [c for c in out if c]


def check_injection(parts: list[str]) -> None:
    try:
        with httpx.Client(timeout=30) as client:
            for i, text in enumerate(parts):
                r = client.post(f"{GUARD_URL}/scan/prompt", json={"text": text, "mode": "document"})
                r.raise_for_status()
                verdict = r.json()
                if verdict.get("block"):
                    where = verdict.get("excerpt")
                    raise HTTPException(422, f"refused: LLM Guard flags passage {i + 1} as prompt injection"
                                             + (f': "{where}"' if where else ""))
    except httpx.HTTPError:
        raise HTTPException(503, "LLM Guard cannot be reached, so the file was not checked and not stored") from None


# ── who is asking ────────────────────────────────────────────────────────────
def user_of(request: Request) -> str:
    user = (request.headers.get("x-webauth-user") or "").strip().lower()
    if not user:
        raise HTTPException(401, "no signed-in user")
    return user


def writer_of(request: Request, kb: str) -> str:
    # a JSON content type cannot be sent cross-site without a CORS preflight, which is never granted here
    if not (request.headers.get("content-type") or "").lower().startswith("application/json"):
        raise HTTPException(415, "send application/json")
    user = user_of(request)
    if user in READONLY:
        raise HTTPException(403, "this login is read-only")
    if kb != "mine" and user not in ADMINS:
        raise HTTPException(403, "only a knowledge base administrator can change this one")
    return user


def doc_name(raw) -> str:
    name = re.sub(r"[^\w .()-]+", "_", str(raw or "").replace("\\", "/").split("/")[-1]).strip(" .")
    if not name.lower().endswith((".txt", ".md")):
        raise HTTPException(400, "only .txt and .md files")
    return name if len(name) <= 100 else name[:90] + name[name.rfind("."):]


# ── routes ───────────────────────────────────────────────────────────────────
@app.get("/healthz")
def healthz():
    return {"ok": True}


@app.post("/retrieve")
def retrieve(payload: dict):
    return {"chunks": search(kb_of(payload.get("kb")), str(payload.get("owner") or "").lower(),
                             payload.get("query") or "", int(payload.get("top_k") or 3))}


@app.get("/kb/list")
def kb_list(request: Request):
    user = user_of(request)
    with httpx.Client(timeout=20) as client:
        kbs = [{"id": kb, "label": label, "writable": user not in READONLY and (kb == "mine" or user in ADMINS), "docs": len(documents(client, kb, user))}
               for kb, (label, _) in KBS.items()]
    return {"user": user, "admin": user in ADMINS, "readonly": user in READONLY, "kbs": kbs,
            "limits": {"chars": MAX_FILE_CHARS, "mineDocs": MINE_MAX_DOCS, "mineHours": MINE_TTL // 3600}}


@app.get("/kb/docs")
def kb_docs(request: Request, kb: str = "shared"):
    user, kb = user_of(request), kb_of(kb)
    with httpx.Client(timeout=20) as client:
        return {"docs": documents(client, kb, user)}


@app.get("/kb/doc")
def kb_doc(request: Request, kb: str = "shared", name: str = ""):
    """A document as plain text, to read it in its own browser tab. Plain text only: nothing in it is ever run as a page."""
    user, kb = user_of(request), kb_of(kb)
    with httpx.Client(timeout=20) as client:
        text = document_text(client, kb, user, name) if name else None
    if text is None:
        raise HTTPException(404, "document not found")
    return Response(text, media_type="text/plain; charset=utf-8",
                    headers={"X-Content-Type-Options": "nosniff", "Content-Security-Policy": "default-src 'none'; sandbox",
                             "Cache-Control": "no-store"})


@app.post("/kb/upload")
def kb_upload(payload: dict, request: Request):
    kb = kb_of(payload.get("kb"))
    user = writer_of(request, kb)
    name, text = doc_name(payload.get("name")), payload.get("text")
    if not isinstance(text, str) or not text.strip():
        raise HTTPException(400, "the file is empty")
    if "\x00" in text:
        raise HTTPException(400, "this is not a text file")
    if len(text) > MAX_FILE_CHARS:
        raise HTTPException(413, f"file too large: {len(text)} characters, the limit is {MAX_FILE_CHARS}")
    parts = chunks_of(text.replace("\r\n", "\n"))
    check_injection(parts)
    now = int(time.time())
    extra = {"added": now, "by": user}
    if kb == "mine":
        extra.update(owner=user, expires=now + MINE_TTL)
    with write_lock, httpx.Client(timeout=60) as client:
        if kb == "mine":
            names = {d["name"] for d in documents(client, kb, user)}
            if name not in names and len(names) >= MINE_MAX_DOCS:
                raise HTTPException(409, f"limit of {MINE_MAX_DOCS} documents reached: delete one first")
        store(client, kb, user, name, parts, extra)
    return {"name": name, "chunks": len(parts)}


@app.post("/kb/delete")
def kb_delete(payload: dict, request: Request):
    kb = kb_of(payload.get("kb"))
    user = writer_of(request, kb)
    name = payload.get("name")
    if not isinstance(name, str) or not name:
        raise HTTPException(400, "name missing")
    flt = {"must": [{"key": "source", "match": {"value": name}}]}
    if kb == "mine":
        flt["must"].append({"key": "owner", "match": {"value": user}})
    with write_lock, httpx.Client(timeout=30) as client:
        delete_points(client, kb, flt)
    return {"deleted": name}


@app.post("/kb/search")
def kb_search(payload: dict, request: Request):
    user = user_of(request)
    return {"chunks": search(kb_of(payload.get("kb")), user, payload.get("query") or "", int(payload.get("top_k") or 3))}


@app.post("/ingest")
def ingest(payload: dict):
    bucket, prefix, kb = payload.get("bucket", "rag-docs"), payload.get("prefix", ""), kb_of(payload.get("kb"))
    if kb == "mine":
        raise HTTPException(400, "private documents are uploaded from the page")
    client_s3, done = s3(), []
    with httpx.Client(timeout=60) as client:
        for page in client_s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix):
            for obj in page.get("Contents", []):
                key = obj["Key"]
                if not key.lower().endswith((".txt", ".md")):
                    continue
                parts = chunks_of(client_s3.get_object(Bucket=bucket, Key=key)["Body"].read().decode("utf-8", "replace"))
                if not parts:
                    continue
                with write_lock:
                    store(client, kb, "", key, parts, {"added": int(time.time())})
                done.append({"source": key, "chunks": len(parts)})
    return {"ingested": done}


def purge_expired() -> None:
    while True:
        try:
            with httpx.Client(timeout=30) as client:
                delete_points(client, "mine", {"must": [{"key": "expires", "range": {"lte": int(time.time())}}]})
        except Exception as exc:
            print(f"purge of expired documents failed: {exc}", flush=True)
        time.sleep(600)


threading.Thread(target=purge_expired, daemon=True).start()
