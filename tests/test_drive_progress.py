import unittest
from unittest.mock import patch

from cloud_runtime import DriveProgress


class DriveProgressTest(unittest.TestCase):
    def test_bytes_and_estimates(self):
        updates = []
        class App:
            report_job_progress = staticmethod(updates.append)
        with patch('cloud_runtime.time.monotonic', return_value=10) as clock:
            progress = DriveProgress(App)
            progress.stage('Downloading saved market file from Google Drive')
            clock.return_value = 12
            progress.download(100, 400)
            clock.return_value = 13
            progress.download(400, 400)
            clock.return_value = 14
            progress.stage('Loading market database')
        self.assertEqual(updates[1]['completed'], 100)
        self.assertEqual(updates[1]['bytes_per_second'], 50)
        self.assertEqual(updates[1]['remaining_seconds'], 6)
        self.assertEqual(updates[2]['remaining_seconds'], 0)
        self.assertEqual(updates[-1]['stage'], 'Loading market database')

    def test_unknown_total(self):
        updates = []
        class App:
            report_job_progress = staticmethod(updates.append)
        progress = DriveProgress(App)
        progress.stage('Downloading saved market file from Google Drive')
        progress.last_publish = 0
        progress.download(1024, None)
        self.assertEqual(updates[-1]['completed'], 1024)
        self.assertIsNone(updates[-1]['remaining_seconds'])


if __name__ == '__main__':
    unittest.main()
