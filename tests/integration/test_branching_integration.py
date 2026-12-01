"""Integration tests for BranchManager workflows (B-09).

Tests the complete branching workflow including API endpoints, database operations,
and integration with session management. The HTTP layer runs through
``httpx.ASGITransport`` on the test event loop so the tenant-aware asyncpg pool
stays loop-bound and is closed once per module.
"""

from __future__ import annotations

import asyncio
import time

import asyncpg
import httpx
import pytest

from app.core.branch_manager import get_branch_manager
from app.core.config import get_settings
from app.core.memory.md_store import MDStore
from app.db import apply_migrations, close_pool
from app.db.session_log import create_session, get_session, list_messages, log_message
from app.main import app


async def _database_reachable() -> bool:
    try:
        conn = await asyncio.wait_for(
            asyncpg.connect(get_settings().database_url), timeout=2.0
        )
    except (OSError, TimeoutError, asyncpg.PostgresError):
        return False
    await conn.close()
    return True


@pytest.fixture(autouse=True)
async def db_ready():
    """Apply migrations and release the loop-bound pool after each test."""
    if not await _database_reachable():
        pytest.skip("PostgreSQL not reachable — run `make db-up` first")
    await apply_migrations()
    yield
    await close_pool()


@pytest.fixture
async def client():
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as http_client:
        yield http_client


async def _branch_parent(session_id: str) -> str | None:
    info = await get_branch_manager().get_branch_info(session_id)
    return info["parent_session_id"] if info else None


class TestBranchingIntegration:
    """Integration tests for complete branching workflows."""

    @pytest.fixture
    def sample_session_data(self):
        """Sample session data for testing."""
        return {
            "title": "Test Session",
            "provider": "anthropic",
            "model": "claude-3-sonnet-20240229",
            "working_dir": "/tmp/test-project",
            "metadata": {"test": True},
        }

    @pytest.fixture
    def sample_message_data(self):
        """Sample message data for testing."""
        return {
            "content": "Hello, this is a test message",
            "provider": "anthropic",
            "model": "claude-3-sonnet-20240229",
            "permission_mode": "strict",
            "allow_list": [],
        }

    @pytest.fixture
    def sample_branch_data(self):
        """Sample branch data for testing."""
        return {"turn_id": None, "branch_name": "test-branch"}

    @pytest.fixture
    async def test_session(self, sample_session_data):
        """Create a test session in the database."""
        return await create_session(**sample_session_data)

    @pytest.fixture
    async def test_session_with_messages(self, test_session):
        """Create a test session with messages."""
        session_id = test_session["session_id"]

        await log_message(session_id, "user", "Hello, world!")
        await log_message(session_id, "assistant", "Hi there! How can I help you?")
        await log_message(session_id, "user", "Can you help me with a coding task?")

        return {
            **(await get_session(session_id)),
            "messages": await list_messages(session_id),
        }

    async def test_create_session_endpoint(self, client, sample_session_data):
        """Test session creation endpoint."""
        response = await client.post("/sessions", json=sample_session_data)

        assert response.status_code == 200
        data = response.json()
        assert "session_id" in data
        assert data["title"] == sample_session_data["title"]
        assert data["provider"] == sample_session_data["provider"]

    async def test_list_sessions_endpoint(self, client, test_session):
        """Test listing sessions endpoint."""
        response = await client.get("/sessions")

        assert response.status_code == 200
        data = response.json()
        assert "items" in data
        assert "total" in data
        assert len(data["items"]) > 0
        assert data["items"][0]["session_id"] == test_session["session_id"]

    async def test_get_session_endpoint(self, client, test_session_with_messages):
        """Test getting session details endpoint."""
        session_id = test_session_with_messages["session_id"]
        response = await client.get(f"/sessions/{session_id}")

        assert response.status_code == 200
        data = response.json()
        assert data["session_id"] == session_id
        assert "messages" in data
        assert len(data["messages"]) > 0

    async def test_fork_session_endpoint_success(
        self, client, test_session_with_messages, sample_branch_data
    ):
        """Test successful session fork endpoint."""
        session_id = test_session_with_messages["session_id"]
        response = await client.post(
            f"/sessions/{session_id}/fork", json=sample_branch_data
        )

        assert response.status_code == 200
        data = response.json()
        assert "session_id" in data
        assert "branch_session_id" in data
        assert "branch_name" in data
        assert data["session_id"] == session_id
        assert data["branch_name"] == sample_branch_data["branch_name"]

    async def test_fork_session_with_turn_id(self, client, test_session_with_messages):
        """Test session fork with specific turn ID."""
        session_id = test_session_with_messages["session_id"]
        branch_data = {
            "turn_id": test_session_with_messages["messages"][1]["id"],
            "branch_name": "specific-turn-branch",
        }

        response = await client.post(f"/sessions/{session_id}/fork", json=branch_data)

        assert response.status_code == 200
        data = response.json()
        assert data["turn_id"] == branch_data["turn_id"]
        assert data["branch_name"] == branch_data["branch_name"]

    async def test_fork_session_invalid_session_id(self, client, sample_branch_data):
        """Test session fork with invalid session ID."""
        invalid_session_id = "non-existent-session-id"
        response = await client.post(
            f"/sessions/{invalid_session_id}/fork", json=sample_branch_data
        )

        assert response.status_code == 400
        data = response.json()
        assert "detail" in data

    async def test_list_branches_endpoint(
        self, client, test_session_with_messages, sample_branch_data
    ):
        """Test listing branches endpoint."""
        session_id = test_session_with_messages["session_id"]

        await client.post(f"/sessions/{session_id}/fork", json=sample_branch_data)

        response = await client.get(f"/sessions/{session_id}/branches")

        assert response.status_code == 200
        data = response.json()
        assert "branches" in data
        assert "total" in data
        assert len(data["branches"]) > 0
        assert data["total"] > 0

    async def test_get_branch_info_endpoint(
        self, client, test_session_with_messages, sample_branch_data
    ):
        """Test getting branch information endpoint."""
        session_id = test_session_with_messages["session_id"]

        fork_response = await client.post(
            f"/sessions/{session_id}/fork", json=sample_branch_data
        )
        branch_id = fork_response.json()["branch_session_id"]

        response = await client.get(f"/sessions/{session_id}/branches/{branch_id}")

        assert response.status_code == 200
        data = response.json()
        assert data["id"] == branch_id
        assert data["name"] == sample_branch_data["branch_name"]
        assert data["parent_session_id"] == session_id

    async def test_get_branch_info_not_found(self, client, test_session_with_messages):
        """Test getting non-existent branch information."""
        session_id = test_session_with_messages["session_id"]
        invalid_branch_id = "non-existent-branch-id"

        response = await client.get(
            f"/sessions/{session_id}/branches/{invalid_branch_id}"
        )

        assert response.status_code == 404
        data = response.json()
        assert "detail" in data

    async def test_delete_branch_endpoint(
        self, client, test_session_with_messages, sample_branch_data
    ):
        """Test deleting a branch endpoint."""
        session_id = test_session_with_messages["session_id"]

        fork_response = await client.post(
            f"/sessions/{session_id}/fork", json=sample_branch_data
        )
        branch_id = fork_response.json()["branch_session_id"]

        response = await client.delete(f"/sessions/{session_id}/branches/{branch_id}")

        assert response.status_code == 200
        data = response.json()
        assert data["branch_id"] == branch_id
        assert data["status"] == "deleted"

    async def test_delete_branch_not_found(self, client, test_session_with_messages):
        """Test deleting non-existent branch."""
        session_id = test_session_with_messages["session_id"]
        invalid_branch_id = "non-existent-branch-id"

        response = await client.delete(
            f"/sessions/{session_id}/branches/{invalid_branch_id}"
        )

        assert response.status_code == 404
        data = response.json()
        assert "detail" in data

    async def test_complete_branching_workflow(
        self, client, sample_session_data, sample_message_data
    ):
        """Test complete branching workflow from start to finish."""
        session_response = await client.post("/sessions", json=sample_session_data)
        assert session_response.status_code == 200
        main_session_id = session_response.json()["session_id"]

        await log_message(main_session_id, "user", "Hello, world!")
        await log_message(main_session_id, "assistant", "Hi there!")

        branch_data = {"branch_name": "feature-branch"}
        fork_response = await client.post(
            f"/sessions/{main_session_id}/fork", json=branch_data
        )
        assert fork_response.status_code == 200
        branch_session_id = fork_response.json()["branch_session_id"]

        branches_response = await client.get(f"/sessions/{main_session_id}/branches")
        assert branches_response.status_code == 200
        branches = branches_response.json()["branches"]
        assert len(branches) == 1
        assert branches[0]["id"] == branch_session_id

        branch_info_response = await client.get(
            f"/sessions/{main_session_id}/branches/{branch_session_id}"
        )
        assert branch_info_response.status_code == 200
        branch_info = branch_info_response.json()
        assert branch_info["id"] == branch_session_id
        assert branch_info["parent_session_id"] == main_session_id

        await log_message(branch_session_id, "user", "This is from the branch!")

        delete_response = await client.delete(
            f"/sessions/{main_session_id}/branches/{branch_session_id}"
        )
        assert delete_response.status_code == 200

        branches_response = await client.get(f"/sessions/{main_session_id}/branches")
        assert branches_response.status_code == 200
        branches = branches_response.json()["branches"]
        assert len(branches) == 0

    async def test_branch_isolation(
        self, client, sample_session_data, sample_message_data
    ):
        """Test that branches are properly isolated from parent sessions."""
        session_response = await client.post("/sessions", json=sample_session_data)
        assert session_response.status_code == 200
        main_session_id = session_response.json()["session_id"]

        await log_message(main_session_id, "user", "Original message")
        await log_message(main_session_id, "assistant", "Original response")

        branch_data = {"branch_name": "isolation-test-branch"}
        fork_response = await client.post(
            f"/sessions/{main_session_id}/fork", json=branch_data
        )
        assert fork_response.status_code == 200
        branch_session_id = fork_response.json()["branch_session_id"]

        await log_message(branch_session_id, "user", "Branch-specific message")

        main_messages = [
            msg for msg in await list_messages(main_session_id) if msg["role"] == "user"
        ]
        assert len(main_messages) == 1
        assert main_messages[0]["content"] == "Original message"

        branch_messages = [
            msg
            for msg in await list_messages(branch_session_id)
            if msg["role"] == "user"
        ]
        assert len(branch_messages) == 2
        assert "Original message" in [msg["content"] for msg in branch_messages]
        assert "Branch-specific message" in [msg["content"] for msg in branch_messages]

    async def test_multiple_branches_from_same_session(
        self, client, sample_session_data
    ):
        """Test creating multiple branches from the same session."""
        session_response = await client.post("/sessions", json=sample_session_data)
        assert session_response.status_code == 200
        main_session_id = session_response.json()["session_id"]

        await log_message(main_session_id, "user", "Hello, world!")
        await log_message(main_session_id, "assistant", "Hi there!")

        branch_names = ["branch-1", "branch-2", "branch-3"]
        branch_ids = []

        for name in branch_names:
            fork_response = await client.post(
                f"/sessions/{main_session_id}/fork", json={"branch_name": name}
            )
            assert fork_response.status_code == 200
            branch_ids.append(fork_response.json()["branch_session_id"])

        branches_response = await client.get(f"/sessions/{main_session_id}/branches")
        assert branches_response.status_code == 200
        branches = branches_response.json()["branches"]
        assert len(branches) == 3

        branch_names_from_response = [branch["name"] for branch in branches]
        assert set(branch_names_from_response) == set(branch_names)

        for branch_id in branch_ids:
            delete_response = await client.delete(
                f"/sessions/{main_session_id}/branches/{branch_id}"
            )
            assert delete_response.status_code == 200

        branches_response = await client.get(f"/sessions/{main_session_id}/branches")
        assert branches_response.status_code == 200
        branches = branches_response.json()["branches"]
        assert len(branches) == 0

    async def test_branch_with_memory_files(
        self, client, tmp_path, monkeypatch, sample_session_data
    ):
        """Test that branches properly copy memory files."""
        working_dir = tmp_path / "test_project"
        working_dir.mkdir()

        modified_session_data = sample_session_data.copy()
        modified_session_data["working_dir"] = str(working_dir)

        session_response = await client.post("/sessions", json=modified_session_data)
        assert session_response.status_code == 200
        main_session_id = session_response.json()["session_id"]

        await log_message(main_session_id, "user", "Hello, memory test")

        memory_files = ["PROJECT.md", "LEARNED.md", "PREFERENCES.md"]
        store = MDStore(tmp_path / "memory")
        monkeypatch.setattr(get_branch_manager(), "md_store", store)

        parent_memory_dir = store.get_session_memory_dir(main_session_id)
        parent_memory_dir.mkdir(parents=True, exist_ok=True)
        for file_name in memory_files:
            (parent_memory_dir / file_name).write_text(
                f"# Content of {file_name}", encoding="utf-8"
            )

        fork_response = await client.post(
            f"/sessions/{main_session_id}/fork",
            json={"branch_name": "memory-test-branch"},
        )
        assert fork_response.status_code == 200
        branch_session_id = fork_response.json()["branch_session_id"]

        branch_memory_dir = store.get_session_memory_dir(branch_session_id)
        for file_name in memory_files:
            copied = branch_memory_dir / file_name
            assert copied.read_text(encoding="utf-8") == f"# Content of {file_name}"

        main_session = await get_session(main_session_id)
        branch_session = await get_session(branch_session_id)

        assert main_session is not None
        assert branch_session is not None
        assert await _branch_parent(branch_session_id) == main_session_id

    async def test_concurrent_branch_creation(self, client, sample_session_data):
        """Test concurrent branch creation."""
        session_response = await client.post("/sessions", json=sample_session_data)
        assert session_response.status_code == 200
        main_session_id = session_response.json()["session_id"]

        await log_message(main_session_id, "user", "Hello, world!")

        branch_names = [
            "concurrent-branch-1",
            "concurrent-branch-2",
            "concurrent-branch-3",
        ]

        async def create_branch(name):
            response = await client.post(
                f"/sessions/{main_session_id}/fork", json={"branch_name": name}
            )
            return response.json()["branch_session_id"]

        branch_ids = await asyncio.gather(
            *[create_branch(name) for name in branch_names]
        )

        branches_response = await client.get(f"/sessions/{main_session_id}/branches")
        assert branches_response.status_code == 200
        branches = branches_response.json()["branches"]
        assert len(branches) == 3

        assert len(set(branch_ids)) == 3

    async def test_branch_error_handling(self, client, sample_session_data):
        """Test error handling in branch operations."""
        session_response = await client.post("/sessions", json=sample_session_data)
        assert session_response.status_code == 200
        main_session_id = session_response.json()["session_id"]

        response = await client.post(
            f"/sessions/{main_session_id}/fork", json={"turn_id": "invalid-turn-id"}
        )
        assert response.status_code == 400

        response = await client.get("/sessions/non-existent-session-id/branches")
        assert response.status_code == 404

        response = await client.get(
            "/sessions/non-existent-session-id/branches/non-existent-branch-id"
        )
        assert response.status_code == 404

        response = await client.delete(
            "/sessions/non-existent-session-id/branches/non-existent-branch-id"
        )
        assert response.status_code == 404

    async def test_branch_with_large_session(self, client, sample_session_data):
        """Test branch creation with large session (many messages)."""
        session_response = await client.post("/sessions", json=sample_session_data)
        assert session_response.status_code == 200
        main_session_id = session_response.json()["session_id"]

        for i in range(50):
            await log_message(main_session_id, "user", f"Message {i}")
            await log_message(main_session_id, "assistant", f"Response {i}")

        fork_response = await client.post(
            f"/sessions/{main_session_id}/fork",
            json={"branch_name": "large-session-branch"},
        )
        assert fork_response.status_code == 200
        branch_session_id = fork_response.json()["branch_session_id"]

        main_session = await get_session(main_session_id)
        branch_session = await get_session(branch_session_id)

        assert main_session is not None
        assert branch_session is not None
        assert await _branch_parent(branch_session_id) == main_session_id

        main_messages = len(await list_messages(main_session_id))
        branch_messages = len(await list_messages(branch_session_id))
        assert branch_messages == main_messages

    async def test_branch_performance(self, client, sample_session_data):
        """Test branch creation performance."""
        session_response = await client.post("/sessions", json=sample_session_data)
        assert session_response.status_code == 200
        main_session_id = session_response.json()["session_id"]

        for i in range(20):
            await log_message(main_session_id, "user", f"Message {i}")

        start_time = time.time()

        fork_response = await client.post(
            f"/sessions/{main_session_id}/fork",
            json={"branch_name": "performance-test-branch"},
        )
        end_time = time.time()

        assert fork_response.status_code == 200
        branch_session_id = fork_response.json()["branch_session_id"]

        creation_time = end_time - start_time
        assert creation_time < 5.0

        branch_session = await get_session(branch_session_id)
        assert branch_session is not None
