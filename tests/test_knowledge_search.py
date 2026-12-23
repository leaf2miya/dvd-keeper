import json
from unittest.mock import MagicMock, patch

import pytest

# モジュールロード時の環境変数をモック
with (
    patch.dict(
        "os.environ",
        {
            "KNOWLEDGE_BASE_ID": "test-kb-id",
            "RETRIEVAL_INSTRUCTION_ID": "test-instruction-id",
            "MEMORY_ID": "test-memory-id",
        },
    ),
    patch("boto3.client"),
):
    from src.handlers.knowledge_search import (
        _build_request,
        _collect_response,
        handler,
    )


def _make_event(body: dict) -> dict:
    return {"body": json.dumps(body)}


def _make_stream_events(answer: str, sources: list[str]) -> list[dict]:
    results = [
        {
            "content": {"text": "doc text"},
            "sourceRetriever": {"identifier": src},
        }
        for src in sources
    ]
    return [
        {
            "result": {
                "generatedResponse": {"answer": answer, "citations": []},
                "results": results,
            }
        }
    ]


class TestBuildRequest:
    def test_without_session(self) -> None:
        """セッションなしのリクエスト構造を検証する。"""
        req = _build_request("DVD検索", 2, None, None)

        assert req["agenticRetrieveConfiguration"]["foundationModelType"] == "MANAGED"
        assert req["agenticRetrieveConfiguration"]["maxAgentIteration"] == 2
        assert req["messages"][0]["content"]["text"] == "DVD検索"
        assert req["generateResponse"] is True
        assert "memoryConfiguration" not in req

    def test_with_session(self) -> None:
        """セッションありのリクエスト構造を検証する。"""
        req = _build_request("DVD検索", 3, "session-1", "user-1")

        assert req["memoryConfiguration"]["memoryId"] == "test-memory-id"
        assert req["memoryConfiguration"]["sessionBinding"]["sessionId"] == "session-1"
        assert req["memoryConfiguration"]["sessionBinding"]["actorId"] == "user-1"


class TestCollectResponse:
    def test_collects_answer_and_sources(self) -> None:
        """回答とソースを正しく収集する。"""
        stream = _make_stream_events("テスト回答", ["doc-1", "doc-2"])
        result = _collect_response(iter(stream))

        assert result["answer"] == "テスト回答"
        assert result["sources"] == ["doc-1", "doc-2"]

    def test_deduplicates_sources(self) -> None:
        """重複するソースを排除する。"""
        stream = _make_stream_events("回答", ["doc-1", "doc-1"])
        result = _collect_response(iter(stream))

        assert result["sources"] == ["doc-1"]

    def test_empty_stream(self) -> None:
        """空のストリームで空レスポンスを返す。"""
        result = _collect_response(iter([]))

        assert result["answer"] == ""
        assert result["sources"] == []


class TestHandler:
    def _mock_client(self, answer: str = "テスト回答", sources: list[str] | None = None) -> MagicMock:
        mock_client = MagicMock()
        stream_events = _make_stream_events(answer, sources or [])
        mock_client.agentic_retrieve_stream.return_value = {"stream": iter(stream_events)}
        return mock_client

    def test_success_without_session(self) -> None:
        """セッションなしの正常系。"""
        with patch("src.handlers.knowledge_search.bedrock_agent_runtime", self._mock_client("回答")):
            resp = handler(_make_event({"query": "DVDを探して"}), None)

        assert resp["statusCode"] == 200
        body = json.loads(resp["body"])
        assert body["answer"] == "回答"

    def test_success_with_session(self) -> None:
        """セッションありの正常系。"""
        with patch("src.handlers.knowledge_search.bedrock_agent_runtime", self._mock_client()):
            resp = handler(
                _make_event({"query": "検索", "sessionId": "s1", "actorId": "u1"}),
                None,
            )

        assert resp["statusCode"] == 200

    def test_missing_query(self) -> None:
        """queryが未指定の場合は400を返す。"""
        resp = handler(_make_event({}), None)

        assert resp["statusCode"] == 400
        assert "query is required" in resp["body"]

    def test_session_without_actor(self) -> None:
        """sessionIdのみでactorId未指定の場合は400を返す。"""
        resp = handler(_make_event({"query": "検索", "sessionId": "s1"}), None)

        assert resp["statusCode"] == 400
        assert "actorId" in resp["body"]

    def test_invalid_json_body(self) -> None:
        """不正なJSONボディの場合は400を返す。"""
        resp = handler({"body": "not-json"}, None)

        assert resp["statusCode"] == 400

    def test_bedrock_error_returns_500(self) -> None:
        """Bedrock呼び出しエラー時は500を返す。"""
        mock_client = MagicMock()
        mock_client.agentic_retrieve_stream.side_effect = Exception("Bedrock error")

        with patch("src.handlers.knowledge_search.bedrock_agent_runtime", mock_client):
            resp = handler(_make_event({"query": "検索"}), None)

        assert resp["statusCode"] == 500

    def test_max_agent_iteration_default(self) -> None:
        """maxAgentIterationのデフォルト値が2であることを検証する。"""
        mock_client = self._mock_client()
        with patch("src.handlers.knowledge_search.bedrock_agent_runtime", mock_client):
            handler(_make_event({"query": "検索"}), None)

        call_kwargs = mock_client.agentic_retrieve_stream.call_args[1]
        assert call_kwargs["agenticRetrieveConfiguration"]["maxAgentIteration"] == 2

    def test_max_agent_iteration_custom(self) -> None:
        """maxAgentIterationのカスタム値が反映されることを検証する。"""
        mock_client = self._mock_client()
        with patch("src.handlers.knowledge_search.bedrock_agent_runtime", mock_client):
            handler(_make_event({"query": "検索", "maxAgentIteration": 5}), None)

        call_kwargs = mock_client.agentic_retrieve_stream.call_args[1]
        assert call_kwargs["agenticRetrieveConfiguration"]["maxAgentIteration"] == 5
