"""
Hybrid retrieval (dense + sparse) with cross-encoder reranking, over code_chunks.

1. Dense: pgvector cosine similarity on the embedding column
2. Sparse: Postgres full-text search on content
3. Merge the two candidate sets via reciprocal rank fusion
4. Rerank the merged top-N with a cross-encoder for final precision
"""
from sqlalchemy import text as sql_text
from sqlalchemy.orm import Session
from openai import OpenAI

from devsquad.config import settings
from devsquad.libs.rag.embedder import embed_text

_client = OpenAI(base_url=settings.LLM_BASE_URL, api_key=settings.HF_TOKEN)

RRF_K = 60  # standard reciprocal-rank-fusion constant


def _dense_search(db: Session, repo_id: str, query_embedding: list[float], top_k: int = 20):
    rows = db.execute(
        sql_text("""
            SELECT id, file_path, symbol_name, chunk_type, content,
                   embedding <=> CAST(:qvec AS vector) AS distance
            FROM code_chunks
            WHERE repo_id = :repo_id
            ORDER BY embedding <=> CAST(:qvec AS vector)
            LIMIT :top_k
        """),
        {"qvec": str(query_embedding), "repo_id": repo_id, "top_k": top_k},
    ).fetchall()
    return [dict(row._mapping) for row in rows]


def _sparse_search(db: Session, repo_id: str, query: str, top_k: int = 20):
    rows = db.execute(
        sql_text("""
            SELECT id, file_path, symbol_name, chunk_type, content,
                   ts_rank(to_tsvector('english', content), plainto_tsquery('english', :query)) AS rank
            FROM code_chunks
            WHERE repo_id = :repo_id
              AND to_tsvector('english', content) @@ plainto_tsquery('english', :query)
            ORDER BY rank DESC
            LIMIT :top_k
        """),
        {"query": query, "repo_id": repo_id, "top_k": top_k},
    ).fetchall()
    return [dict(row._mapping) for row in rows]


def _reciprocal_rank_fusion(dense: list[dict], sparse: list[dict]) -> list[dict]:
    scores: dict[str, float] = {}
    by_id: dict[str, dict] = {}
    for rank, row in enumerate(dense):
        scores[row["id"]] = scores.get(row["id"], 0) + 1.0 / (RRF_K + rank + 1)
        by_id[row["id"]] = row
    for rank, row in enumerate(sparse):
        scores[row["id"]] = scores.get(row["id"], 0) + 1.0 / (RRF_K + rank + 1)
        by_id[row["id"]] = row
    merged = sorted(by_id.values(), key=lambda r: scores[r["id"]], reverse=True)
    return merged


def _rerank(query: str, candidates: list[dict], top_n: int = 5) -> list[dict]:
    if not candidates:
        return []
    # HONEST FLAG: this /rerank call shape is my best expectation for a
    # cross-encoder reranker exposed through an OpenAI-compatible gateway, but
    # it was NOT verified against a live endpoint (no network access when this
    # was written) — the exact path/payload for BAAI/bge-reranker-v2-m3 via
    # your specific gateway may differ. Check that first if reranking seems to
    # always be falling through to the except branch below. The except branch
    # itself is real and safe either way: hybrid search still returns
    # relevant results without reranking, just with slightly lower precision.
    try:
        response = _client.post(
            "/rerank",
            body={"model": settings.RERANKER_MODEL, "query": query,
                  "documents": [c["content"] for c in candidates]},
            cast_to=dict,
        )
        order = sorted(response["results"], key=lambda r: r["relevance_score"], reverse=True)
        ranked = [candidates[r["index"]] for r in order[:top_n]]
        return ranked
    except Exception:
        # Reranker call failed or isn't supported by the configured gateway/model —
        # fall back to the fused hybrid-search order rather than failing the request.
        return candidates[:top_n]


def retrieve_context(db: Session, repo_id: str, query: str, top_n: int = 5) -> list[str]:
    query_embedding = embed_text(query)
    dense = _dense_search(db, repo_id, query_embedding, top_k=20)
    sparse = _sparse_search(db, repo_id, query, top_k=20)
    fused = _reciprocal_rank_fusion(dense, sparse)[:20]
    reranked = _rerank(query, fused, top_n=top_n)
    return [f"# {r['file_path']} :: {r.get('symbol_name') or '(module)'}\n{r['content']}" for r in reranked]
