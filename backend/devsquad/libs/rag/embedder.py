"""Embeds code chunks using a Hugging Face embedding model, via the same gateway client."""
from devsquad.config import settings
from devsquad.libs.llm_gateway.client import build_llm_client

_client = build_llm_client(settings.HF_TOKEN)


def embed_text(text: str) -> list[float]:
    response = _client.embeddings.create(model=settings.EMBEDDING_MODEL, input=text)
    return response.data[0].embedding


def embed_batch(texts: list[str]) -> list[list[float]]:
    response = _client.embeddings.create(model=settings.EMBEDDING_MODEL, input=texts)
    return [item.embedding for item in response.data]
