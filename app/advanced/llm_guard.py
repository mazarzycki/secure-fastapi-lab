from dataclasses import dataclass, field

from fastapi import HTTPException, status
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.repositories import get_order_for_user
from app.routers.products import sanitize_review_html


@dataclass
class Caller:
    user_id: int
    tenant_id: int
    role: str
    scopes: set[str] = field(default_factory=set)


@dataclass
class Chunk:                      # one piece of a document in the retrieval index
    text: str
    tenant_id: int
    allowed_roles: set[str]
    source: str


# ---------- 1. Retrieval: filter by permission BEFORE anything reaches the model ----------

def retrieve_for(caller: Caller, index: list[Chunk], query: str, k: int = 5) -> list[Chunk]:
    visible = [c for c in index
               if c.tenant_id == caller.tenant_id and caller.role in c.allowed_roles]
    words = set(query.lower().split())                      # stand-in for vector similarity
    visible.sort(key=lambda c: -len(words & set(c.text.lower().split())))
    return visible[:k]
    # With a vector database, pass the same conditions as a metadata FILTER in the query,
    # never as "please only use documents for tenant 7" in the prompt.


# ---------- 2. Tools: the model may only REQUEST actions; your code decides ----------

class OrderStatusArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    order_id: int = Field(gt=0)


class RefundArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    order_id: int = Field(gt=0)
    reason: str = Field(max_length=200)


TOOLS = {
    "get_order_status": {"args": OrderStatusArgs, "scope": "orders:read", "confirm": False},
    "refund_order": {"args": RefundArgs, "scope": "refunds:create", "confirm": True},
}


def authorize_tool_call(caller: Caller, name: str, arguments: dict) -> dict:
    """Validate a tool call proposed by the model. Returns what to do next."""
    tool = TOOLS.get(name)
    if tool is None:
        return {"status": "rejected", "reason": "unknown tool"}
    try:
        args = tool["args"].model_validate(arguments)       # same validation as any request
    except ValidationError:
        return {"status": "rejected", "reason": "invalid arguments"}
    if tool["scope"] not in caller.scopes:                  # the USER's permissions, not the model's
        return {"status": "rejected", "reason": "not permitted"}
    if tool["confirm"]:                                     # side effects need a human click
        return {"status": "needs_confirmation", "tool": name, "args": args.model_dump()}
    return {"status": "approved", "tool": name, "args": args.model_dump()}


async def execute_tool(session, caller: Caller, decision: dict) -> dict:
    """Run an approved (or human-confirmed) call. Access to the SPECIFIC object is checked
    again here: having the orders:read scope means "your orders", not "order 1043"."""
    if decision.get("status") != "approved":
        raise ValueError("only approved tool calls can run")
    if decision["tool"] == "get_order_status":
        order = await get_order_for_user(session, decision["args"]["order_id"], caller.user_id)
        if order is None:                                   # missing, or someone else's: same answer
            return {"error": "order not found"}
        return {"order_id": order.id, "status": order.status}
    raise ValueError(f"no executor for {decision['tool']}")


# ---------- 3. Output: model text is untrusted text ----------

def render_model_output(text: str) -> str:
    """Before inserting model output into HTML, sanitize it like user content (Part 6.4)."""
    return sanitize_review_html(text)


# ---------- 4. Cost: reserve the budget BEFORE calling the model ----------

async def reserve_tokens(redis, caller: Caller, max_tokens: int, daily_budget: int = 50_000) -> int:
    """Book the worst case (input + max output) up front. Charging only after the call
    lets ten parallel requests all pass the check and overspend the budget together."""
    key = f"llm_tokens:{caller.user_id}"
    async with redis.pipeline(transaction=True) as pipe:
        pipe.incrby(key, max_tokens)                          # atomic: in-flight calls count too
        pipe.expire(key, 24 * 3600, nx=True)
        used, _ = await pipe.execute()
    if used > daily_budget:
        await redis.decrby(key, max_tokens)                   # give the reservation back
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Daily AI budget used up")
    return max_tokens


async def settle_tokens(redis, caller: Caller, reserved: int, actually_used: int) -> None:
    """After the call: return the part of the reservation that wasn't used."""
    await redis.decrby(f"llm_tokens:{caller.user_id}", max(reserved - actually_used, 0))
