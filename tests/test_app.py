import logging
import re

import arrow
import pytest
from werkzeug.datastructures import MultiDict

import scout_sync.app.app as app_module
from scout_sync.config import config


def stored_events():
    return [
        {
            'id': 'manual-late',
            'datetime': '2026-08-06T19:30',
            'location': '<b>Late</b>',
            'league': 'Liga B',
            'opponent': 'Opponent B',
            'scouters': ['Bob'],
            'schedule_info': None},
        {
            'id': 'dbb-early',
            'datetime': '2026-08-05T18:00',
            'location': 'Early Hall',
            'league': 'Liga A',
            'opponent': 'Opponent A',
            'scouters': ['Alice'],
            'schedule_info': {'match_id': 'match-1', 'league_id': 'league-1'}}]


def test_page_and_fragments_render_sorted_escaped_and_locked(app_env):
    app_env['database'].store_json(stored_events())
    client = app_env['client']

    page = client.get('/list')
    events_fragment = client.get('/list/events')
    editor = client.get('/list/edit')
    summary_script = client.get('/list/assignment_summary.js')
    editor_script = client.get('/list/event_editor.js')
    toast_script = client.get('/list/toast.js')

    assert page.status_code == 200
    page_body = page.get_data(as_text=True)
    assert '<title>Scouting Test</title>' in page_body
    assert 'bootstrap-5.3.3.min.css' in page_body
    assert 'htmx-2.0.4.min.js' in page_body
    assert 'toast.js' in page_body
    assert 'assignment_summary.js' in page_body
    assert 'event_editor.js' in page_body
    assert 'hx-on:edit-mode-saved=' in page_body
    assert 'hx-get="/list/events"' in page_body
    assert 'hx-trigger="load"' in page_body
    assert 'id="assignmentSummaryToggle"' in page_body
    assert 'role="switch"' in page_body
    assert 'aria-controls="assignmentSummary"' in page_body
    assert 'aria-expanded="false"' in page_body
    assert 'stroke-width="2"' in page_body
    assert '<section id="assignmentSummary"' in page_body
    assert 'id="assignmentSummaryTable"' in page_body
    assert 'id="assignmentSummaryBody"' in page_body
    assert 'id="passwordVisibilityToggle"' in page_body
    assert 'aria-controls="pwInput"' in page_body
    assert 'BBL / Euro' in page_body
    assert '>ProA<' in page_body
    assert '>Sonstige<' in page_body
    assert '>Gesamt<' in page_body
    assert 'hidden>' in page_body
    assert 'Early Hall' not in page_body
    events_body = events_fragment.get_data(as_text=True)
    assert 'Early Hall' in events_body
    assert '&lt;b&gt;Late&lt;/b&gt;' in events_body
    assert 'table-hover' not in events_body
    assert 'id="assignmentSummary"' not in events_body
    assert 'id="assignmentSummaryTable"' not in events_body
    assert (
        "this.querySelector('.upcoming')?.scrollIntoView({ block: 'start' })"
        in events_body)
    assert 'hx-trigger="focus from:window"' in events_body
    assert 'hx-trigger="focus from:window"' not in editor.get_data(as_text=True)
    assert 'id="editorFeedback"' not in page_body
    assert 'id="editorFeedback"' not in editor.get_data(as_text=True)
    assert 'id="toastContainer"' not in page_body
    assert events_fragment.get_data(as_text=True).count('id="toastContainer"') == 1
    editor_body = editor.get_data(as_text=True)
    assert editor_body.count('id="toastContainer"') == 1
    assert 'class="toast show' not in editor_body
    assert '05.08.26' in events_fragment.get_data(as_text=True)
    assert '06.08.26' in events_fragment.get_data(as_text=True)

    assert editor.status_code == 200
    assert 'value="Alice"' in editor_body
    assert 'value="Bob"' in editor_body
    assert 'hx-on::after-swap=' in editor_body
    assert (
        'hx-on::after-request="document.getElementById(\'pwInput\').value = \'\'"'
        in editor_body)
    assert "this.lastElementChild?.scrollIntoView({ block: 'nearest' })" in editor_body
    assert 'id="assignmentSummary"' not in editor_body
    assert editor_body.count('data-assignment-league') == 2
    assert editor_body.count('data-assignment-scouter') == 6
    assert 'name="event_ids"' not in editor_body
    assert 'data-event-field="date"' in editor_body
    assert 'data-original-scouters=' in editor_body
    assert "data-original-scouters='[\"Alice\"]'" in editor_body
    assert "data-original-scouters='[\"Bob\"]'" in editor_body
    assert summary_script.status_code == 200
    assert 'leagueCategory' in summary_script.get_data(as_text=True)
    assert editor_script.status_code == 200
    assert 'htmx:configRequest' in editor_script.get_data(as_text=True)
    assert 'setPasswordVisibility' in editor_script.get_data(as_text=True)
    assert toast_script.status_code == 200
    assert 'htmx:load' in toast_script.get_data(as_text=True)

    manual_row = editor_body.split('data-game-id="manual-late"', 1)[1].split('</tr>', 1)[0]
    dbb_row = editor_body.split('data-game-id="dbb-early"', 1)[1].split('</tr>', 1)[0]
    assert 'disabled' not in manual_row
    assert 'readonly' not in manual_row
    assert 'disabled' in dbb_row
    assert 'readonly' in dbb_row
    assert manual_row.count('name="events[manual-late][scouters]"') == 3
    assert dbb_row.count('name="events[dbb-early][scouters]"') == 3


def test_empty_database_feedback_targets_footer(app_env):
    response = app_env['client'].get('/list/events')
    body = response.get_data(as_text=True)

    assert response.status_code == 200
    assert '<div id="toastContainer"' in body
    assert 'Es sind noch keine Spieltermine verfügbar.' in body
    assert '<section id="eventView"' in body
    assert 'class="toast show text-bg-warning"' in body


def test_new_manual_row_has_unique_server_id_and_three_scouters(app_env):
    client = app_env['client']

    first = client.get('/list/edit/row').get_data(as_text=True)
    second = client.get('/list/edit/row').get_data(as_text=True)
    first_id = re.search(r'data-game-id="(manual-[0-9a-f]{32})"', first).group(1)
    second_id = re.search(r'data-game-id="(manual-[0-9a-f]{32})"', second).group(1)

    assert first_id != second_id
    assert f'data-game-id="{first_id}"' in first
    assert 'data-new-event="true"' in first
    assert 'data-dirty="false"' in first
    assert first.count(f'name="events[{first_id}][scouters]"') == 3
    assert second.count(f'name="events[{second_id}][scouters]"') == 3


def event_patch(event_id, operation='update', password='secret', **fields):
    data = [
        ('password', password),
        (f'events[{event_id}][operation]', operation)]
    for field, value in fields.items():
        values = value if field == 'scouters' else [value]
        for field_value in values:
            data.append((f'events[{event_id}][{field}]', field_value))
    return MultiDict(data)


def submit_data(password='secret', date='2026-08-10'):
    return event_patch(
        'manual-submit',
        operation='create',
        password=password,
        date=date,
        time='19:30',
        location='Main Hall',
        league='Liga C',
        opponent='Opponent C',
        scouters=['Alice'])


def test_submit_creates_event_and_enqueues_once(app_env):
    response = app_env['client'].post('/list/edit', data=submit_data())

    saved = app_env['database'].json_events()
    body = response.get_data(as_text=True)
    assert response.status_code == 200
    assert response.headers['HX-Trigger-After-Swap'] == 'edit-mode-saved'
    assert 'eventView' in body
    assert 'gespeichert' in body
    assert 'id="toastContainer"' in body
    assert 'class="toast show text-bg-success"' in body
    assert saved[0]['id'] == 'manual-submit'
    assert saved[0]['scouters'] == ['Alice']
    assert len(app_env['scheduler'].jobs) == 1
    assert app_env['scheduler'].jobs[0][0] == (app_module._sync_job,)
    assert app_env['scheduler'].jobs[0][1] == {'kwargs': {'source': 'database'}}


def test_wrong_password_keeps_feedback_target_and_does_not_write(app_env):
    response = app_env['client'].post(
        '/list/edit',
        data=submit_data(password='wrong'))

    assert response.status_code == 200
    assert 'HX-Trigger-After-Swap' not in response.headers
    assert response.headers['HX-Retarget'] == '#toastContainer'
    assert response.headers['HX-Reswap'] == 'outerHTML'
    assert 'Passwort' in response.get_data(as_text=True)
    assert response.get_data(as_text=True).count('id="toastContainer"') == 1
    assert app_env['database'].json_events() == []
    assert app_env['database'].writes == []
    assert app_env['scheduler'].jobs == []


def test_invalid_date_keeps_feedback_target_and_does_not_write(app_env):
    response = app_env['client'].post(
        '/list/edit',
        data=submit_data(date='not-a-date'))

    assert response.status_code == 200
    assert response.headers['HX-Retarget'] == '#toastContainer'
    assert response.headers['HX-Reswap'] == 'outerHTML'
    assert 'Fehler beim Speichern' in response.get_data(as_text=True)
    assert response.get_data(as_text=True).count('id="toastContainer"') == 1
    assert app_env['database'].json_events() == []
    assert app_env['database'].writes == []
    assert app_env['scheduler'].jobs == []


def test_scouters_only_patch_preserves_other_fields_and_schedule_info(app_env):
    app_env['database'].store_json(stored_events())

    response = app_env['client'].post(
        '/list/edit',
        data=event_patch('dbb-early', scouters=['Bob']))

    saved = {event['id']: event for event in app_env['database'].json_events()}
    assert response.status_code == 200
    assert saved['dbb-early']['datetime'].startswith('2026-08-05 18:00:00')
    assert saved['dbb-early']['location'] == 'Early Hall'
    assert saved['dbb-early']['league'] == 'Liga A'
    assert saved['dbb-early']['opponent'] == 'Opponent A'
    assert saved['dbb-early']['scouters'] == ['Bob']
    assert saved['dbb-early']['schedule_info'] == {
        'match_id': 'match-1',
        'league_id': 'league-1'}
    assert len(app_env['scheduler'].jobs) == 1


def test_empty_scouter_patch_clears_scouters_without_replacing_event(app_env):
    app_env['database'].store_json(stored_events())

    response = app_env['client'].post(
        '/list/edit',
        data=MultiDict([
            ('password', 'secret'),
            ('events[manual-late][operation]', 'update'),
            ('events[manual-late][scouters]', '')]))

    saved = {event['id']: event for event in app_env['database'].json_events()}
    assert response.status_code == 200
    assert saved['manual-late']['location'] == '<b>Late</b>'
    assert saved['manual-late']['scouters'] == []
    assert len(app_env['scheduler'].jobs) == 1


def test_date_only_patch_preserves_existing_time(app_env):
    app_env['database'].store_json(stored_events())

    app_env['client'].post(
        '/list/edit',
        data=event_patch('manual-late', date='2026-08-11'))

    saved = app_env['database'].json_events()
    manual_event = next(event for event in saved if event['id'] == 'manual-late')
    assert manual_event['datetime'].startswith('2026-08-11 19:30:00')


def test_sequential_disjoint_patches_preserve_both_changes(app_env):
    app_env['database'].store_json(stored_events())

    first = app_env['client'].post(
        '/list/edit',
        data=event_patch('manual-late', location='Updated Hall'))
    second = app_env['client'].post(
        '/list/edit',
        data=event_patch('manual-late', league='Updated League'))

    saved = app_env['database'].json_events()
    manual_event = next(event for event in saved if event['id'] == 'manual-late')
    assert first.status_code == 200
    assert second.status_code == 200
    assert manual_event['location'] == 'Updated Hall'
    assert manual_event['league'] == 'Updated League'
    assert len(app_env['scheduler'].jobs) == 2


def test_same_field_patches_use_last_write_wins(app_env):
    app_env['database'].store_json(stored_events())

    app_env['client'].post(
        '/list/edit',
        data=event_patch('manual-late', opponent='First Opponent'))
    app_env['client'].post(
        '/list/edit',
        data=event_patch('manual-late', opponent='Second Opponent'))

    saved = app_env['database'].json_events()
    manual_event = next(event for event in saved if event['id'] == 'manual-late')
    assert manual_event['opponent'] == 'Second Opponent'


def test_omitted_events_are_not_deleted(app_env):
    app_env['database'].store_json(stored_events())

    app_env['client'].post(
        '/list/edit',
        data=event_patch('manual-late', location='Updated Hall'))

    saved = app_env['database'].json_events()
    assert {event['id'] for event in saved} == {'manual-late', 'dbb-early'}


def test_explicit_manual_delete_removes_only_that_event(app_env):
    app_env['database'].store_json(stored_events())

    response = app_env['client'].post(
        '/list/edit',
        data=event_patch('manual-late', operation='delete'))

    saved = app_env['database'].json_events()
    assert response.status_code == 200
    assert [event['id'] for event in saved] == ['dbb-early']
    assert len(app_env['scheduler'].jobs) == 1


def test_delete_of_missing_event_is_idempotent(app_env):
    app_env['database'].store_json([stored_events()[1]])
    current_events = app_env['database'].json_events()

    response = app_env['client'].post(
        '/list/edit',
        data=event_patch('manual-late', operation='delete'))

    assert response.status_code == 200
    assert app_env['database'].json_events() == current_events
    assert app_env['database'].writes == []
    assert app_env['scheduler'].jobs == []


def test_update_of_missing_event_returns_reload_feedback_without_write(app_env):
    app_env['database'].store_json([stored_events()[1]])
    original_events = app_env['database'].json_events()

    response = app_env['client'].post(
        '/list/edit',
        data=event_patch('manual-late', location='Updated Hall'))

    assert response.status_code == 200
    assert 'gelöscht' in response.get_data(as_text=True)
    assert app_env['database'].json_events() == original_events
    assert app_env['database'].writes == []
    assert app_env['scheduler'].jobs == []


def test_schedule_event_fields_cannot_be_changed_by_request(app_env):
    app_env['database'].store_json(stored_events())
    original_events = app_env['database'].json_events()

    response = app_env['client'].post(
        '/list/edit',
        data=event_patch('dbb-early', location='Changed Hall'))

    assert response.status_code == 200
    assert 'Fehler beim Speichern' in response.get_data(as_text=True)
    assert app_env['database'].json_events() == original_events
    assert app_env['database'].writes == []
    assert app_env['scheduler'].jobs == []


def test_schedule_event_cannot_be_deleted_by_request(app_env):
    app_env['database'].store_json(stored_events())
    original_events = app_env['database'].json_events()

    response = app_env['client'].post(
        '/list/edit',
        data=event_patch('dbb-early', operation='delete'))

    assert response.status_code == 200
    assert 'Fehler beim Speichern' in response.get_data(as_text=True)
    assert app_env['database'].json_events() == original_events
    assert app_env['database'].writes == []
    assert app_env['scheduler'].jobs == []


def test_new_event_without_scouters_uses_empty_list(app_env):
    response = app_env['client'].post(
        '/list/edit',
        data=event_patch(
            'manual-empty',
            operation='create',
            date='2026-08-10'))

    saved = app_env['database'].json_events()
    assert response.status_code == 200
    assert saved[0]['id'] == 'manual-empty'
    assert saved[0]['scouters'] == []


def test_unknown_scouter_rejects_entire_patch(app_env):
    app_env['database'].store_json(stored_events())
    original_events = app_env['database'].json_events()

    response = app_env['client'].post(
        '/list/edit',
        data=event_patch('manual-late', scouters=['Unknown']))

    assert response.status_code == 200
    assert 'Fehler beim Speichern' in response.get_data(as_text=True)
    assert app_env['database'].json_events() == original_events
    assert app_env['database'].writes == []
    assert app_env['scheduler'].jobs == []


def test_unknown_patch_field_rejects_without_deleting_stored_events(app_env):
    app_env['database'].store_json(stored_events())
    original_events = app_env['database'].json_events()

    response = app_env['client'].post(
        '/list/edit',
        data=MultiDict([
            ('password', 'secret'),
            ('events[manual-late][operation]', 'update'),
            ('events[manual-late][schedule_info]', 'None')]))

    assert response.status_code == 200
    assert 'Fehler beim Speichern' in response.get_data(as_text=True)
    assert app_env['database'].json_events() == original_events
    assert app_env['database'].writes == []
    assert app_env['scheduler'].jobs == []


def test_noop_patch_does_not_write_or_enqueue(app_env):
    app_env['database'].store_json(stored_events())
    original_events = app_env['database'].json_events()

    response = app_env['client'].post(
        '/list/edit',
        data=event_patch('manual-late'))

    assert response.status_code == 200
    assert 'keine Änderungen' in response.get_data(as_text=True)
    assert app_env['database'].json_events() == original_events
    assert app_env['database'].writes == []
    assert app_env['scheduler'].jobs == []


def test_migrated_routes_exist_and_hx_routes_do_not(app_env):
    client = app_env['client']

    for path in ('/list/events', '/list/edit', '/list/edit/row'):
        assert client.get(path).status_code == 200
    assert client.post('/list/edit', data={'password': 'wrong'}).status_code == 200
    assert client.get('/list/hx/events').status_code == 404
    assert client.post('/list/hx/edit').status_code in (404, 405)


def test_app_startup_schedules_sync_and_league_scan_jobs(app_env, monkeypatch):
    monkeypatch.setattr(type(config), 'sync_interval', property(lambda _: 60))
    monkeypatch.setattr(
        type(config), 'scan_leagues_interval', property(lambda _: 1440))

    app_module.app_startup()

    jobs = {kwargs['id']: (args, kwargs) for args, kwargs in app_env['scheduler'].jobs}
    assert jobs['schedule-sync'][0] == (app_module._sync_job, 'interval')
    assert jobs['schedule-sync'][1]['minutes'] == 60
    assert jobs['scan-leagues'][0] == (
        app_module.update_schedule_leagues, 'interval')
    assert jobs['scan-leagues'][1]['minutes'] == 1440


def test_app_startup_skips_league_scan_job_without_interval(
        app_env, monkeypatch):
    monkeypatch.setattr(type(config), 'sync_interval', property(lambda _: None))
    monkeypatch.setattr(
        type(config), 'scan_leagues_interval', property(lambda _: None))

    app_module.app_startup()

    assert app_env['scheduler'].jobs == []


def test_database_error_shows_feedback_in_view_and_editor(app_env):
    app_env['database'].available = False
    client = app_env['client']

    events = client.get('/list/events')
    editor = client.get('/list/edit')

    for response in (events, editor):
        body = response.get_data(as_text=True)
        assert response.status_code == 200
        assert 'Die Spieltermine konnten nicht geladen werden.' in body
        assert 'class="toast show text-bg-danger"' in body
        assert body.count('id="toastContainer"') == 1
    assert 'noch keine Spieltermine' not in events.get_data(as_text=True)


def test_database_error_on_submit_returns_feedback_without_enqueue(app_env):
    app_env['database'].available = False

    response = app_env['client'].post('/list/edit', data=submit_data())

    assert response.status_code == 200
    assert response.headers['HX-Retarget'] == '#toastContainer'
    assert 'Fehler beim Speichern' in response.get_data(as_text=True)
    assert app_env['scheduler'].jobs == []


def test_scouter_patch_keeps_invitation_state_of_unchanged_scouters(app_env):
    app_env['database'].store_json(stored_events(), invited=True)

    app_env['client'].post(
        '/list/edit',
        data=event_patch('dbb-early', scouters=['Alice', 'Bob']))

    assert app_env['database'].events['dbb-early'].scouters == ['Alice', 'Bob']
    assert app_env['database'].invited['dbb-early'] == {'Alice': True, 'Bob': False}


def test_sync_job_without_errors_schedules_no_retry(app_env, monkeypatch):
    sources = []
    monkeypatch.setattr(app_module, 'sync', lambda source: sources.append(source) or True)

    app_module._sync_job('schedule')

    assert sources == ['schedule']
    assert app_env['scheduler'].jobs == []


@pytest.mark.parametrize('result', [False, RuntimeError('database not available')])
def test_failed_sync_job_schedules_calendar_retry(app_env, monkeypatch, caplog, result):
    def failing_sync(source):
        if isinstance(result, Exception):
            raise result

        return result

    monkeypatch.setattr(app_module, 'sync', failing_sync)
    monkeypatch.setattr(type(config), 'calendar_retry_interval', property(lambda _: 7))
    before = arrow.now()

    with caplog.at_level(logging.WARNING):
        app_module._sync_job('schedule')

    (args, kwargs), = app_env['scheduler'].jobs
    assert args == (app_module._sync_job, 'date')
    assert kwargs['kwargs'] == {'source': 'database'}
    assert kwargs['id'] == 'calendar-retry'
    assert kwargs['replace_existing'] is True
    assert kwargs['misfire_grace_time'] is None
    assert before.shift(minutes=7) <= arrow.get(kwargs['run_date']) <= arrow.now().shift(minutes=7)
    assert 'Calendar sync is repeated in 7 minutes' in caplog.text


def test_calendar_retry_repeats_until_sync_succeeds(app_env, monkeypatch):
    results = iter([False, False, True])
    monkeypatch.setattr(app_module, 'sync', lambda source: next(results))

    app_module._sync_job('database')
    for _ in range(2):
        args, kwargs = app_env['scheduler'].jobs[-1]
        args[0](**kwargs['kwargs'])

    assert len(app_env['scheduler'].jobs) == 2
    assert all(kwargs['id'] == 'calendar-retry' for _, kwargs in app_env['scheduler'].jobs)


def test_missing_submit_password_rejects_every_password(app_env):
    del app_env['database'].settings['submit_pw']

    response = app_env['client'].post('/list/edit', data=submit_data())

    assert response.headers['HX-Retarget'] == '#toastContainer'
    assert 'Passwort falsch.' in response.get_data(as_text=True)
    assert app_env['database'].writes == []
    assert app_env['scheduler'].jobs == []


def test_editor_offers_active_and_assigned_scouters(app_env):
    app_env['database'].scouters = [
        {'name': 'Alice', 'email': 'alice@example.com', 'active': True},
        {'name': 'Bob', 'email': 'bob@example.com', 'active': False},
        {'name': 'Carol', 'email': None, 'active': False}]
    app_env['database'].store_json(stored_events()[:1])
    client = app_env['client']

    editor = client.get('/list/edit').get_data(as_text=True)
    new_row = client.get('/list/edit/row').get_data(as_text=True)

    assert 'value="Alice"' in editor
    assert 'value="Bob" selected' in editor
    assert 'value="Carol"' not in editor
    assert 'value="Alice"' in new_row
    assert 'value="Bob"' not in new_row
