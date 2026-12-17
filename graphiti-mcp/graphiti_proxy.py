import datetime
import os

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel

from graphiti_core import Graphiti
from graphiti_core.llm_client.config import LLMConfig
from graphiti_core.llm_client.gemini_client import GeminiClient
from graphiti_core.embedder.gemini import GeminiEmbedder, GeminiEmbedderConfig

TOKEN = os.environ["PROXY_TOKEN"]
DEFAULT_GROUP_ID = os.environ.get("GRAPHITI_GROUP_ID", "agents")

app = FastAPI()
_graphiti: Graphiti | None = None


def check_auth(authorization: str | None):
    if authorization != f"Bearer {TOKEN}":
        raise HTTPException(status_code=401, detail="unauthorized")


async def get_graphiti() -> Graphiti:
    global _graphiti
    if _graphiti is None:
        llm = GeminiClient(
            config=LLMConfig(
                api_key=os.environ["GOOGLE_API_KEY"],
                model="gemini-2.5-flash",
                small_model="gemini-2.5-flash",
            )
        )
        embedder = GeminiEmbedder(
            config=GeminiEmbedderConfig(
                api_key=os.environ["GOOGLE_API_KEY"], embedding_model="gemini-embedding-001"
            )
        )
        _graphiti = Graphiti(
            uri=os.environ["NEO4J_URI"],
            user=os.environ["NEO4J_USER"],
            password=os.environ["NEO4J_PASSWORD"],
            llm_client=llm,
            embedder=embedder,
        )
    return _graphiti


class AddBody(BaseModel):
    name: str
    episode_body: str
    source_description: str = "cloud routine"
    group_id: str | None = None


class SearchBody(BaseModel):
    query: str
    limit: int = 5
    group_id: str | None = None


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.post("/add")
async def add(body: AddBody, authorization: str | None = Header(default=None)):
    check_auth(authorization)
    g = await get_graphiti()
    gid = body.group_id or DEFAULT_GROUP_ID
    await g.add_episode(
        name=body.name,
        episode_body=body.episode_body,
        source_description=body.source_description,
        reference_time=datetime.datetime.now(datetime.timezone.utc),
        group_id=gid,
    )
    return {"ok": True, "group_id": gid}


@app.post("/search")
async def search(body: SearchBody, authorization: str | None = Header(default=None)):
    check_auth(authorization)
    g = await get_graphiti()
    gid = body.group_id or DEFAULT_GROUP_ID
    results = await g.search(body.query, group_ids=[gid], num_results=body.limit)
    return {"facts": [r.fact for r in results]}
