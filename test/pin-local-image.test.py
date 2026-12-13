#!/usr/bin/env python3
"""Check local release pinning and refusal of a mismatched imported image."""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('pin', Path(__file__).resolve().parents[1] / 'scripts/pin-local-image.py')
pin = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pin)
CONFIG = 'sha256:' + 'a' * 64
DIGEST = 'sha256:' + 'b' * 64
REF = 'docker.io/library/lira@' + DIGEST


class PinTests(unittest.TestCase):
    def test_artifacts_digest_alias_is_supported(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manifest = root / 'apps/artifacts/deployment.yaml'
            manifest.parent.mkdir(parents=True)
            original = 'containers:\n- name: artifacts\n  image: artifacts:latest\n  imagePullPolicy: Never\n'
            manifest.write_text(original)
            ref = 'docker.io/library/artifacts@' + DIGEST
            result = subprocess.CompletedProcess([], 0, json.dumps({'reference': ref, 'image_id': CONFIG}), '')
            with patch.object(pin, '__file__', str(root / 'scripts/pin-local-image.py')), \
                 patch.object(sys, 'argv', ['pin', 'artifacts', '--expected-image-id', CONFIG]), \
                 patch.object(subprocess, 'run', return_value=result):
                pin.main()
            self.assertEqual(manifest.read_text(), original.replace('artifacts:latest', ref))

    def test_updates_only_application_image(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manifest = root / 'apps/lira/deployment.yaml'
            manifest.parent.mkdir(parents=True)
            original = 'containers:\n- name: lira\n  image: lira:latest\n  imagePullPolicy: Never\n'
            manifest.write_text(original)
            result = subprocess.CompletedProcess([], 0, json.dumps({'reference': REF, 'image_id': CONFIG}), '')
            with patch.object(pin, '__file__', str(root / 'scripts/pin-local-image.py')), \
                 patch.object(sys, 'argv', ['pin', 'lira', '--expected-image-id', CONFIG]), \
                 patch.object(subprocess, 'run', return_value=result):
                pin.main()
            self.assertEqual(manifest.read_text(), original.replace('lira:latest', REF))

    def test_mismatched_import_is_never_tagged(self):
        def output(args, **kwargs):
            if args[1:4] == ('ctr', 'images', 'list'):
                return 'REF TYPE DIGEST\ndocker.io/library/lira:latest manifest ' + DIGEST + '\n'
            if args[1:4] == ('ctr', 'content', 'get'):
                return json.dumps({'config': {'digest': 'sha256:' + 'c' * 64}})
            raise AssertionError(args)
        with patch.object(sys, 'argv', ['remote', 'lira', CONFIG]), \
             patch.object(subprocess, 'check_output', side_effect=output), \
             patch.object(subprocess, 'check_call') as mutate:
            with self.assertRaises(AssertionError):
                exec(pin.REMOTE, {})
            mutate.assert_not_called()


if __name__ == '__main__':
    unittest.main()
