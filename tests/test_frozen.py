"""The frozen demo configuration (config/demo.json, week 11).

The first test is the guard: if the prompt, a controller limit, a decoding
setting, the retrieval settings or a data/evaluation file changes, it fails
until the configuration is deliberately frozen again (python -m gepeto.frozen write).
"""

import copy
import json

from fastapi.testclient import TestClient

from gepeto import frozen
from gepeto.api import create_app


def test_the_code_and_data_match_the_frozen_configuration() -> None:
    document = frozen.load_frozen()
    assert document is not None, "config/demo.json is missing"
    assert frozen.differences(document) == []
    assert document["fingerprint"] == frozen.config_fingerprint()
    assert document["model_build"]["name"] == "qwen2.5:3b" and len(document["model_build"]["digest"]) == 64


def test_any_change_is_reported() -> None:
    document = frozen.load_frozen()
    changed = copy.deepcopy(frozen.current_config())
    changed["prompt"]["sha256"] = "0" * 64
    changed["controller"]["max_tool_calls"] = 7
    found = frozen.differences(document, config=changed)
    assert [d.split(":")[0] for d in found] == ["controller.max_tool_calls", "prompt.sha256"]
    other_model = {**document["model_build"], "digest": "f" * 64}
    assert any(d.startswith("model_build.digest") for d in frozen.differences(document, model_info=other_model))
    assert frozen.config_fingerprint(changed) != document["fingerprint"]


def test_the_api_reports_whether_the_frozen_configuration_is_running(db_path, index_dir) -> None:
    document = frozen.load_frozen()

    class FrozenModel:
        async def describe(self):
            return {**document["model_build"], "options": {}}

    class OtherModel:
        async def describe(self):
            return {**document["model_build"], "digest": "f" * 64, "options": {}}

    for model, matches in ((FrozenModel(), True), (OtherModel(), False)):
        with TestClient(create_app(db_path=db_path, index_dir=index_dir, model=model)) as client:
            status = client.get("/api/model").json()["frozen_config"]
        assert status["matches"] is matches and status["model_checked"] is True
        assert status["fingerprint"] == document["fingerprint"]
    json.dumps(frozen.current_config())  # serializable as written into the reports
