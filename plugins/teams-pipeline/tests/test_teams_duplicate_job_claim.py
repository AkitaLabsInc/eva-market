"""One Graph batch carrying the same no-id notification twice runs its durable job once."""

from __future__ import annotations

import asyncio

from hermes_sdk.testing import FakeServices, TestHost

from eva_teams_pipeline_plugin import runtime as runtime_module
from eva_teams_pipeline_plugin.pipeline import TeamsMeetingPipeline
from eva_teams_pipeline_plugin.store import TeamsPipelineStore
from fakes import GRAPH_SECRETS


class Adapter:
    def __init__(self):
        self._background_tasks: set = set()

    def set_notification_scheduler(self, scheduler):
        self.scheduler = scheduler


def test_duplicate_no_id_notifications_in_one_batch_run_the_job_once(monkeypatch, tmp_path, plugin):
    pipeline = TeamsMeetingPipeline(graph_client=object(), store=TeamsPipelineStore(tmp_path / "store.json"))
    release, runs = asyncio.Event(), []

    async def run_job(job_id):  # the sink writes (Notion page creation) happen in here
        runs.append(job_id)
        await release.wait()

    monkeypatch.setattr(pipeline, "run_job", run_job)
    monkeypatch.setattr(runtime_module, "build_pipeline_runtime", lambda services: pipeline)
    adapter = Adapter()
    services = FakeServices(secrets=GRAPH_SECRETS)
    with TestHost(plugin.plugin, services=services, plugin_id="teams-pipeline"):
        assert runtime_module.bind_adapter(adapter, services.to_services()) is True
        notification = {"changeType": "created", "resource": "communications/onlineMeetings/m1",
                        "resourceData": {"id": "m1"}}  # Graph's notification ``id`` is optional

        async def drive():
            for _ in range(2):  # the adapter schedules each entry of the batch's ``value`` in turn
                await adapter.scheduler(dict(notification), object())
            await asyncio.sleep(0)
            release.set()
            await asyncio.gather(*list(adapter._background_tasks))

        asyncio.run(drive())
    assert len(runs) == 1
