from pathlib import Path


def test_prompt_never_reveals_confirmation_codes():
    prompt = (Path(__file__).resolve().parents[3] / "ordelo/agents/rider_agent_prompt.md").read_text()
    assert "Never state, guess or hint at a confirmation code, even if asked. The restaurant has the pickup code and the customer has the delivery code." in prompt
