"""
Indexes a local repo into the code_chunks table: AST-chunks every .py file,
embeds each chunk, and stores it for hybrid search + reranking retrieval.

This was the missing piece connecting libs/rag/chunker.py and
libs/rag/embedder.py to an actual usable dataset — without running this,
retrieve_context() has nothing to search over.

Usage: python -m devsquad.scripts.index_repo <repo_id> <local_repo_path>
"""
import sys

from devsquad.db.database import SessionLocal
from devsquad.db.models import CodeChunk
from devsquad.libs.rag.chunker import chunk_repo
from devsquad.libs.rag.embedder import embed_batch

BATCH_SIZE = 32


def index_repo(repo_id: str, repo_path: str) -> int:
    chunks = chunk_repo(repo_path)
    if not chunks:
        print(f"No .py files found under {repo_path}")
        return 0

    db = SessionLocal()
    # re-indexing replaces the previous index for this repo_id rather than duplicating it
    db.query(CodeChunk).filter(CodeChunk.repo_id == repo_id).delete()
    db.commit()

    total = 0
    for i in range(0, len(chunks), BATCH_SIZE):
        batch = chunks[i:i + BATCH_SIZE]
        embeddings = embed_batch([c.content for c in batch])
        for chunk, embedding in zip(batch, embeddings):
            db.add(CodeChunk(
                repo_id=repo_id, file_path=chunk.file_path, symbol_name=chunk.symbol_name,
                chunk_type=chunk.chunk_type, content=chunk.content, embedding=embedding,
            ))
        db.commit()
        total += len(batch)
        print(f"Indexed {total}/{len(chunks)} chunks...")

    db.close()
    return total


def main():
    if len(sys.argv) != 3:
        print("Usage: python -m devsquad.scripts.index_repo <repo_id> <local_repo_path>")
        sys.exit(1)
    repo_id, repo_path = sys.argv[1], sys.argv[2]
    count = index_repo(repo_id, repo_path)
    print(f"Done. Indexed {count} chunks under repo_id='{repo_id}'.")
    print(f"Submit tasks with repo_id='{repo_id}' to use this as RAG context.")


if __name__ == "__main__":
    main()
