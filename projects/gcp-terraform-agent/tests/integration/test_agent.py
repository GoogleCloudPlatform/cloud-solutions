# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Integration test verifying streaming response from the orchestrator."""

from app.agent import root_agent
from google.adk.agents.run_config import RunConfig, StreamingMode
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types


def test_agent_stream() -> None:
    """Verifies streaming response from the Terraform orchestrator."""
    session_service = InMemorySessionService()
    session = session_service.create_session_sync(
        user_id="test_user",
        app_name="test",
    )
    runner = Runner(
        agent=root_agent,
        session_service=session_service,
        app_name="test",
    )

    message = types.Content(
        role="user",
        parts=[
            types.Part.from_text(
                text="How do I supply a Pricing Calculator estimate?"
            )
        ],
    )

    events = list(
        runner.run(
            new_message=message,
            user_id="test_user",
            session_id=session.id,
            run_config=RunConfig(streaming_mode=StreamingMode.SSE),
        )
    )
    assert len(events) > 0
    assert any(
        event.content
        and event.content.parts
        and any(part.text for part in event.content.parts)
        for event in events
    )
