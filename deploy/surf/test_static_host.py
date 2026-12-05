"""Offline regression checks. No Docker daemon or network required."""
import hashlib
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('surf_host',Path(__file__).with_name('static-host.py'))
host = importlib.util.module_from_spec(spec)
spec.loader.exec_module(host)


class DeployTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name).resolve()
        (self.root/'public').mkdir()
        self.config=self.root/'Caddyfile'
        self.original=b'other.example {\n    respond "existing"\n}\n'
        self.config.write_bytes(self.original)
        self.inode=self.config.stat().st_ino
        self.reloads=0
        self.fail=False
        mounts=[{'Type':'bind','Source':str(self.config),'Destination':host.CONF},
                {'Type':'bind','Source':str(self.root/'public'),'Destination':'/srv'}]
        for mock in (patch.object(host,'command',return_value=json.dumps(mounts).encode()),
                     patch.object(host,'docker_cmd',side_effect=self.docker)):
            mock.start()
            self.addCleanup(mock.stop)

    def docker(self,args,data=None):
        if args[:2]==['caddy','adapt']:
            return b'{}'
        if args[:2]==['caddy','validate']:
            self.assertIn(self.original,data)
            self.assertEqual(data.count(b'surf.rdan.cc {'),1)
            return b''
        if args[:2]==['caddy','reload']:
            self.reloads+=1
            if self.fail and self.reloads==1:
                raise RuntimeError('simulated reload failure')
            return b''
        if args==['cat',host.CONF]:
            return self.config.read_bytes()
        if args==['cat',host.SERVE]:
            return (self.root/'public/surf/index.html').read_bytes()
        self.failTest(str(args))

    def invoke(self,data=b'first',apply=True,static_only=False):
        return host.run_deploy(self.root,data,hashlib.sha256(data).hexdigest(),apply,static_only)

    def test_create_update_repeat(self):
        self.invoke(apply=False)
        self.assertFalse((self.root/'public/surf').exists())
        self.assertFalse((self.root/'.surf-planner').exists())
        self.invoke()
        self.assertTrue(self.config.read_bytes().startswith(self.original))
        self.invoke(b'second')
        self.assertIn('Already',self.invoke(b'second'))
        self.assertEqual(self.reloads,1)
        self.assertEqual(self.config.stat().st_ino,self.inode)
        self.assertEqual((self.root/'public/surf/index.html').read_bytes(),b'second')

    def test_failed_reload_restores_both(self):
        self.fail=True
        with self.assertRaisesRegex(RuntimeError,'previous files restored'):
            self.invoke()
        self.assertEqual(self.reloads,2)
        self.assertEqual(self.config.read_bytes(),self.original)
        self.assertEqual(self.config.stat().st_ino,self.inode)
        self.assertFalse((self.root/'public/surf/index.html').exists())
        self.assertFalse((self.root/'.surf-planner/state.json').exists())

    def test_scoped_api_upgrade_and_static_rollback(self):
        self.invoke(static_only=True)
        static = self.config.read_bytes()
        self.assertNotIn(b'/api/forecast',static)
        self.assertIn('Surf routes',self.invoke(b'second',apply=False))
        self.assertEqual(self.config.read_bytes(),static)
        self.invoke(b'second')
        self.assertIn(b'reverse_proxy /api/forecast 172.19.0.1:8793',self.config.read_bytes())
        self.assertTrue(self.config.read_bytes().startswith(self.original))
        self.invoke(static_only=True)
        self.assertEqual(self.config.read_bytes(),static)
        self.assertEqual(self.config.stat().st_ino,self.inode)
        self.assertEqual(self.reloads,3)

    def test_manual_change_is_preserved(self):
        self.invoke()
        page=self.root/'public/surf/index.html'
        page.write_bytes(b'owner edited')
        with self.assertRaisesRegex(ValueError,'differs'):
            self.invoke(b'second')
        self.assertEqual(page.read_bytes(),b'owner edited')

    def test_foreign_page_and_duplicate_host(self):
        dest=self.root/'public/surf/index.html'
        dest.parent.mkdir()
        dest.write_text('existing')
        with self.assertRaisesRegex(ValueError,'no ownership'):
            self.invoke()
        dest.unlink()
        self.config.write_bytes(b'surf.rdan.cc {\nrespond "mine"\n}\n')
        with self.assertRaisesRegex(ValueError,'unmanaged Surf'):
            self.invoke()

    def test_bad_release_digest(self):
        with self.assertRaisesRegex(ValueError,'SHA-256'):
            host.run_deploy(self.root,b'new','0'*64,True)
        self.assertEqual(self.config.read_bytes(),self.original)


if __name__=='__main__':
    unittest.main()
