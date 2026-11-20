import asyncio
from io import BytesIO
import threading
import time
import unittest
from unittest.mock import patch

import pandas as pd
from fastapi import HTTPException, UploadFile

import main
from main import DatasetRegistry


class FakeClock:
    def __init__(self):
        self.value = 0.0

    def __call__(self):
        return self.value


class ObservableLock:
    def __init__(self):
        self._lock = threading.RLock()
        self.worker_attempted = threading.Event()

    def __enter__(self):
        if threading.current_thread().name == 'blocked-registry-get':
            self.worker_attempted.set()
        self._lock.acquire()
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self._lock.release()


class DatasetRegistryTests(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.registry = DatasetRegistry(idle_ttl=10, max_lifetime=30, clock=self.clock)
        self.frame = pd.DataFrame({'value': [1, 2]})

    def test_metadata_uses_monotonic_creation_and_access_times(self):
        entry = self.registry.add('one', self.frame, 'sample.csv')
        self.assertEqual(entry['created_at'], 0)
        self.assertEqual(entry['last_access_at'], 0)
        self.clock.value = 3
        loaded = self.registry.get('one')
        self.assertEqual(loaded['created_at'], 0)
        self.assertEqual(loaded['last_access_at'], 3)
        self.assertIs(loaded['frame'], self.frame)
        self.assertEqual(loaded['filename'], 'sample.csv')

    def test_get_reads_clock_after_waiting_for_registry_lock(self):
        self.registry.add('one', self.frame, 'sample.csv')
        observable_lock = ObservableLock()
        self.registry.lock = observable_lock
        result = []

        def read_dataset():
            result.append(self.registry.get('one'))

        observable_lock.__enter__()
        worker = threading.Thread(target=read_dataset, name='blocked-registry-get')
        worker.start()
        try:
            self.assertTrue(observable_lock.worker_attempted.wait(timeout=2))
            self.clock.value = 4
        finally:
            observable_lock.__exit__(None, None, None)
        worker.join(timeout=2)
        self.assertFalse(worker.is_alive())
        self.assertEqual(result[0]['last_access_at'], 4)

    def test_lazy_access_expires_idle_dataset_and_removes_it(self):
        self.registry.add('one', self.frame, 'sample.csv')
        self.clock.value = 10
        self.assertIsNone(self.registry.get('one'))
        self.assertNotIn('one', self.registry.datasets)

    def test_hard_lifetime_expires_even_with_recent_access(self):
        registry = DatasetRegistry(idle_ttl=100, max_lifetime=8, clock=self.clock)
        registry.add('one', self.frame, 'sample.csv')
        for now in (3, 6, 7):
            self.clock.value = now
            self.assertIsNotNone(registry.get('one'))
        self.clock.value = 8
        self.assertIsNone(registry.get('one'))

    def test_registry_rejects_non_finite_lifetimes(self):
        for invalid in (float('nan'), float('inf'), float('-inf')):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                DatasetRegistry(idle_ttl=invalid, max_lifetime=10, clock=self.clock)
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                DatasetRegistry(idle_ttl=10, max_lifetime=invalid, clock=self.clock)

    def test_configuration_rejects_non_finite_or_non_positive_seconds(self):
        for invalid in ('nan', 'inf', '-inf', '0', '-1'):
            with self.subTest(invalid=invalid), patch.dict('os.environ', {'TEST_DATASET_TTL': invalid}):
                with self.assertRaises(RuntimeError):
                    main._positive_seconds('TEST_DATASET_TTL', 3600)

    def test_cleanup_removes_only_expired_entries(self):
        self.registry.add('expired', self.frame, 'old.csv')
        self.registry.add('active', self.frame, 'new.csv')
        self.clock.value = 5
        self.registry.get('active')
        self.clock.value = 10
        self.assertEqual(self.registry.cleanup_expired(), 1)
        self.assertNotIn('expired', self.registry.datasets)
        self.assertIn('active', self.registry.datasets)

    def test_delete_removes_entry_and_active_snapshot_keeps_frame_alive(self):
        self.registry.add('one', self.frame, 'sample.csv')
        active_snapshot = self.registry.get('one')
        self.assertTrue(self.registry.delete('one'))
        self.assertIsNone(self.registry.get('one'))
        self.assertEqual(active_snapshot['frame']['value'].tolist(), [1, 2])

    def test_active_request_can_finish_after_concurrent_delete(self):
        self.registry.add('one', self.frame, 'sample.csv')
        acquired = threading.Event()
        continue_request = threading.Event()
        result = []

        def active_request():
            item = self.registry.get('one')
            acquired.set()
            continue_request.wait(timeout=2)
            result.extend(item['frame']['value'].tolist())

        worker = threading.Thread(target=active_request)
        worker.start()
        self.assertTrue(acquired.wait(timeout=2))
        self.assertTrue(self.registry.delete('one'))
        self.assertIsNone(self.registry.get('one'))
        continue_request.set()
        worker.join(timeout=2)
        self.assertFalse(worker.is_alive())
        self.assertEqual(result, [1, 2])

    def test_concurrent_get_and_delete_never_raise_key_error(self):
        self.registry.add('one', self.frame, 'sample.csv')
        start = threading.Barrier(3)
        failures = []
        observations = []

        def reader():
            try:
                start.wait(timeout=2)
                for _ in range(500):
                    item = self.registry.get('one')
                    observations.append(None if item is None else item['frame']['value'].iloc[0])
            except Exception as exc:
                failures.append(exc)

        def remover():
            try:
                start.wait(timeout=2)
                for _ in range(100):
                    self.registry.delete('one')
            except Exception as exc:
                failures.append(exc)

        threads = [threading.Thread(target=reader), threading.Thread(target=remover)]
        for thread in threads:
            thread.start()
        start.wait(timeout=2)
        for thread in threads:
            thread.join(timeout=2)
        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertEqual(failures, [])
        self.assertTrue(observations)


class DatasetApiLifecycleTests(unittest.TestCase):
    def setUp(self):
        with main.dataset_registry.lock:
            main.datasets.clear()

    def tearDown(self):
        with main.dataset_registry.lock:
            main.datasets.clear()

    def test_cors_exposes_dataset_error_code_header(self):
        cors = next(middleware for middleware in main.app.user_middleware
                    if middleware.cls.__name__ == 'CORSMiddleware')
        response_messages = []

        async def api_response(scope, receive, send):
            await send({
                'type': 'http.response.start',
                'status': 404,
                'headers': [(b'x-error-code', b'dataset_not_found')],
            })
            await send({'type': 'http.response.body', 'body': b'{}'})

        async def verify_exposed_header():
            middleware = cors.cls(api_response, *cors.args, **cors.kwargs)

            async def receive():
                return {'type': 'http.request', 'body': b'', 'more_body': False}

            async def send(message):
                response_messages.append(message)

            await middleware({
                'type': 'http',
                'asgi': {'version': '3.0'},
                'http_version': '1.1',
                'method': 'GET',
                'scheme': 'http',
                'path': '/api/dataset/missing',
                'raw_path': b'/api/dataset/missing',
                'query_string': b'',
                'headers': [(b'origin', b'http://localhost:5501')],
                'client': ('127.0.0.1', 12345),
                'server': ('localhost', 5501),
            }, receive, send)

        asyncio.run(verify_exposed_header())
        response_start = next(message for message in response_messages
                              if message['type'] == 'http.response.start')
        response_headers = dict(response_start['headers'])
        exposed_headers = response_headers[b'access-control-expose-headers'].decode()
        self.assertIn('x-error-code', [header.strip().lower()
                                      for header in exposed_headers.split(',')])

    def test_delete_existing_dataset_returns_204_and_removes_it(self):
        dataset_id = 'existing'
        main.dataset_registry.add(dataset_id, pd.DataFrame({'value': [1]}), 'one.csv')
        route = next(route for route in main.app.routes
                     if getattr(route, 'path', None) == '/api/dataset/{dataset_id}' and 'DELETE' in route.methods)
        self.assertEqual(route.status_code, 204)
        self.assertIsNone(main.delete_dataset(dataset_id))
        self.assertNotIn(dataset_id, main.datasets)
        with self.assertRaises(HTTPException) as missing:
            main.get_profile(dataset_id)
        self.assertEqual(missing.exception.status_code, 404)
        self.assertEqual(missing.exception.detail, 'Dataset not found. Upload it again; datasets are temporary.')
        self.assertEqual(missing.exception.headers['X-Error-Code'], 'dataset_not_found')

    def test_delete_unknown_dataset_has_stable_error_code(self):
        with self.assertRaises(HTTPException) as missing:
            main.delete_dataset('unknown')
        self.assertEqual(missing.exception.status_code, 404)
        self.assertEqual(missing.exception.detail, 'Dataset not found. Upload it again; datasets are temporary.')
        self.assertEqual(missing.exception.headers['X-Error-Code'], 'dataset_not_found')

    def test_expired_dataset_is_removed_and_reports_stable_missing_code(self):
        clock = FakeClock()
        registry = DatasetRegistry(idle_ttl=5, max_lifetime=10, clock=clock)
        registry.add('expired', pd.DataFrame({'value': [1]}), 'old.csv')
        clock.value = 5
        with patch.object(main, 'dataset_registry', registry):
            with self.assertRaises(HTTPException) as missing_get:
                main.get_dataset('expired')
            self.assertEqual(missing_get.exception.headers['X-Error-Code'], 'dataset_not_found')
            registry.add('expired-delete', pd.DataFrame({'value': [1]}), 'old.csv')
            clock.value = 10
            with self.assertRaises(HTTPException) as missing_delete:
                main.delete_dataset('expired-delete')
            self.assertEqual(missing_delete.exception.status_code, 404)
            self.assertEqual(missing_delete.exception.headers['X-Error-Code'], 'dataset_not_found')
            self.assertNotIn('expired-delete', registry.datasets)

    def test_upload_profiles_before_registry_insert(self):
        events = []
        original_profile = main.profile
        original_add = main.dataset_registry.add

        def profile_then_record(frame):
            events.append('profile')
            return original_profile(frame)

        def record_add(*args, **kwargs):
            events.append('insert')
            return original_add(*args, **kwargs)

        with patch('main.profile', side_effect=profile_then_record), \
             patch.object(main.dataset_registry, 'add', side_effect=record_add):
            response = asyncio.run(main.upload(UploadFile(filename='sample.csv', file=BytesIO(b'value\n1\n2\n'))))

        self.assertEqual(events, ['profile', 'insert'])
        entry = main.dataset_registry.get(response['dataset_id'])
        self.assertEqual(entry['filename'], 'sample.csv')
        self.assertIn('created_at', entry)
        self.assertIn('last_access_at', entry)

    def test_workbook_upload_and_sheet_switch_use_independent_frames(self):
        workbook = BytesIO()
        with pd.ExcelWriter(workbook, engine='openpyxl') as writer:
            pd.DataFrame({'order_value': [10, 20]}).to_excel(writer, sheet_name='Orders', index=False)
            pd.DataFrame({'return_reason': ['damaged']}).to_excel(writer, sheet_name='Returns', index=False)

        response = asyncio.run(main.upload(UploadFile(filename='store.xlsx', file=BytesIO(workbook.getvalue()))))
        self.assertEqual(response['sheet_names'], ['Orders', 'Returns'])
        self.assertEqual(response['selected_sheet'], 'Orders')
        dataset_id = response['dataset_id']
        switched = main.select_worksheet(dataset_id, main.WorksheetSelection(sheet_name='Returns'))
        self.assertEqual(switched['selected_sheet'], 'Returns')
        self.assertEqual(switched['profile']['rows'], 1)
        self.assertEqual(switched['profile']['columns'], 1)
        self.assertEqual(main.get_preview(dataset_id)['columns'][0]['name'], 'return_reason')
        restored = main.get_profile(dataset_id)
        self.assertEqual(restored['selected_sheet'], 'Returns')
        self.assertEqual(restored['sheet_names'], ['Orders', 'Returns'])
        with self.assertRaises(HTTPException) as invalid:
            main.select_worksheet(dataset_id, main.WorksheetSelection(sheet_name='Missing'))
        self.assertEqual(invalid.exception.status_code, 422)

    def test_export_is_pretty_printed_and_keeps_existing_report_fields(self):
        dataset_id = 'export-pretty'
        main.dataset_registry.add(dataset_id, pd.DataFrame({'value': [1]}), 'one.csv')
        response = main.export(dataset_id)
        self.assertEqual(response.media_type, 'application/json')
        self.assertEqual(response.headers['content-disposition'], 'attachment; filename="datapilot-report.json"')
        body = response.body.decode()
        self.assertIn('\n  "filename":', body)
        import json
        report = json.loads(body)
        self.assertEqual(set(report), {'filename', 'profile', 'quality', 'eda'})

    def test_profile_failure_does_not_insert_dataset(self):
        frame = pd.DataFrame({'value': [1]})
        with patch('main.read_dataset', return_value=frame), patch('main.profile', side_effect=RuntimeError('profile failed')):
            with self.assertRaises(RuntimeError):
                asyncio.run(main.upload(UploadFile(filename='sample.csv', file=BytesIO(b'value\n1\n'))))
        self.assertEqual(main.datasets, {})

    def test_lifespan_starts_periodic_cleanup_and_awaits_shutdown(self):
        calls = []

        def cleanup_spy():
            calls.append(time.monotonic())
            return 0

        async def exercise_lifespan():
            with patch('main.DATASET_CLEANUP_INTERVAL_SECONDS', 0.01), \
                 patch('main.cleanup_expired_datasets', side_effect=cleanup_spy):
                async with main.lifespan(main.app):
                    task = main.app.state.dataset_cleanup_task
                    await asyncio.sleep(0.04)
                    self.assertGreaterEqual(len(calls), 2)
                    self.assertFalse(task.done())
                self.assertTrue(task.cancelled())

        asyncio.run(exercise_lifespan())


if __name__ == '__main__':
    unittest.main()
