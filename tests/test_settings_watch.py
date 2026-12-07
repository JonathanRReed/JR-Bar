from jrbar.settings_watch import SettingsWatcher


def test_first_dirty_event_dispatches_and_followers_coalesce(tmp_path):
    notifications = []
    watcher = SettingsWatcher([tmp_path / "settings.json"], start=False, on_change=lambda: notifications.append(True))
    assert watcher.changed(now=0)
    watcher._mark_dirty()
    watcher._mark_dirty()
    assert notifications == [True]
    assert watcher.changed(now=1)
    watcher._mark_dirty()
    assert notifications == [True, True]
    watcher.close()
