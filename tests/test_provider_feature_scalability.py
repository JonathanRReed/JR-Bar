from dataclasses import replace

from jrbar.provider_feature_settings import project_collection_settings, project_presentation_settings
from jrbar.provider_usage_settings import default_provider_usage_settings


def test_projections_cover_a_large_provider_and_account_catalog():
    base = default_provider_usage_settings()
    many = replace(base, providers=base.providers + tuple(
        replace(base.preference("codex"), source_instance_id=f"synthetic-{index}")
        for index in range(106)))
    assert len(project_collection_settings(many).providers) == len(base.providers) + 106
    assert len(project_presentation_settings(many).providers) == len(base.providers) + 106
