import json
import logging
import os
from typing import Any

import boto3

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

KNOWLEDGE_BASE_ID = os.environ["KNOWLEDGE_BASE_ID"]
RETRIEVAL_INSTRUCTION_ID = os.environ["RETRIEVAL_INSTRUCTION_ID"]
MEMORY_ID = os.environ["MEMORY_ID"]

bedrock_agent_runtime = boto3.client("bedrock-agent-runtime")


def _build_request(
    query: str,
    max_agent_iteration: int,
    session_id: str | None,
    actor_id: str | None,
) -> dict[str, Any]:
    """Build the agentic_retrieve_stream request dict.

    Args:
        query: The search query text.
        max_agent_iteration: Maximum number of agent iterations.
        session_id: Optional session ID for conversation history.
        actor_id: Optional actor ID, required when session_id is provided.

    Returns:
        Request dict for agentic_retrieve_stream.
    """
    request: dict[str, Any] = {
        "agenticRetrieveConfiguration": {
            "foundationModelType": "MANAGED",
            "maxAgentIteration": max_agent_iteration,
        },
        "messages": [
            {
                "content": {"text": query},
                "role": "user",
            }
        ],
        "retrievers": [
            {
                "configuration": {
                    "knowledgeBase": {
                        "knowledgeBaseId": KNOWLEDGE_BASE_ID,
                    }
                }
            }
        ],
        "retrievalInstructionConfiguration": {
            "retrievalInstructionId": RETRIEVAL_INSTRUCTION_ID,
        },
        "generateResponse": True,
    }

    if session_id is not None:
        request["memoryConfiguration"] = {
            "memoryId": MEMORY_ID,
            "sessionBinding": {
                "actorId": actor_id,
                "sessionId": session_id,
            },
        }

    return request


def _collect_response(stream: Any) -> dict[str, Any]:
    """Collect the agentic retrieve stream into a response dict.

    Args:
        stream: EventStream from agentic_retrieve_stream response.

    Returns:
        Dict containing answer text and citation sources.
    """
    answer = ""
    sources: list[str] = []

    for event in stream:
        if "result" in event:
            generated = event["result"].get("generatedResponse", {})
            if generated.get("answer"):
                answer = generated["answer"]
            for result in event["result"].get("results", []):
                source = result.get("sourceRetriever", {}).get("identifier", "")
                if source and source not in sources:
                    sources.append(source)

    return {"answer": answer, "sources": sources}


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Handle knowledge search requests via API Gateway HTTP API.

    Args:
        event: API Gateway HTTP API event.
        context: Lambda context object.

    Returns:
        API Gateway HTTP response dict.
    """
    try:
        body: dict[str, Any] = json.loads(event.get("body") or "{}")
    except json.JSONDecodeError:
        return _error_response(400, "Invalid JSON body")

    query: str | None = body.get("query")
    if not query:
        return _error_response(400, "query is required")

    max_agent_iteration: int = int(body.get("maxAgentIteration", 2))
    session_id: str | None = body.get("sessionId")
    actor_id: str | None = body.get("actorId")

    if session_id is not None and not actor_id:
        return _error_response(400, "actorId is required when sessionId is provided")

    try:
        request = _build_request(query, max_agent_iteration, session_id, actor_id)
        response = bedrock_agent_runtime.agentic_retrieve_stream(**request)
        result = _collect_response(response["stream"])
        return {
            "statusCode": 200,
            "headers": {"Content-Type": "application/json"},
            "body": json.dumps(result, ensure_ascii=False),
        }
    except Exception as e:
        logger.error("agentic_retrieve_stream failed: %s", e)
        return _error_response(500, "Internal server error")


def _error_response(status_code: int, message: str) -> dict[str, Any]:
    """Build an error response dict.

    Args:
        status_code: HTTP status code.
        message: Error message.

    Returns:
        API Gateway HTTP response dict.
    """
    return {
        "statusCode": status_code,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps({"error": message}),
    }
