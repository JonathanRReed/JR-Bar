"""Delete variant: a controller class built without application_composition
has no webhook sender of its own, so nothing can bypass webhook_delivery."""
from __future__ import annotations

from jrbar import _status_bar_production, daemon_controller


def test_the_uncomposed_controller_has_no_unvalidated_webhook_sender() -> None:
    assert getattr(daemon_controller.StatusBarController, "post_webhook", None) is None, (
        "daemon_controller.StatusBarController still defines a webhook sender that "
        "does not go through webhook_delivery"
    )


def test_the_production_controller_still_sends_webhooks() -> None:
    sender = vars(_status_bar_production.JRStatusBarController)["post_webhook"]
    assert "_webhook_service" in sender.__code__.co_names
