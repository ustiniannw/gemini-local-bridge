"""Deployment regression in disposable copies and a Python without site packages."""
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
import venv

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = '03_启动脚本/启动与检查.ps1'
CONFIG_DIR = '02_配置文件'
CONFIG = '本机配置.json'
URL = 'Gemini连接地址.txt'
TOKEN = '隧道密钥.txt'
RUNTIME = '04_运行程序'
VENDOR = '代理依赖'
PROXY = 'MCP兼容代理.py'
SUMMARY = '汇总：'
PRIVATE_ERROR = '缺少私有 urllib3'
SECRET = 'deployment-fixture-credential-must-not-be-printed'


class SetupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.area = tempfile.TemporaryDirectory(prefix='bridge setup 中文 spaces ')
        cls.base = Path(cls.area.name)
        venv.EnvBuilder(with_pip=False).create(cls.base/'python')
        cls.python = cls.base/'python/Scripts/python.exe'
        probe = subprocess.run([str(cls.python),'-I','-c',"import importlib.util; assert importlib.util.find_spec('urllib3') is None"],capture_output=True)
        assert probe.returncode == 0, 'Disposable interpreter must not have global urllib3'

    @classmethod
    def tearDownClass(cls):
        cls.area.cleanup()

    def setUp(self):
        self.root = self.base/self._testMethodName
        shutil.copytree(ROOT,self.root,ignore=shutil.ignore_patterns('__pycache__','*.pyc','local.json','本机配置.json','gemini-url.txt','Gemini连接地址.txt','tunnel-token.txt','隧道密钥.txt','logs','运行日志'))
        self.config = {'python_exe':str(self.python),'bridge_exe':str(self.python),'bridge_port':self.free_port(),'proxy_port':self.free_port(),'tunnel_mode':'external'}
        while self.config['bridge_port']==self.config['proxy_port']: self.config['proxy_port']=self.free_port()
        (self.root/CONFIG_DIR/CONFIG).write_text(json.dumps(self.config),encoding='utf-8')
        (self.root/CONFIG_DIR/URL).write_text('https://mcp.example.test/gemini-mcp/'+SECRET,encoding='utf-8')

    @staticmethod
    def free_port():
        with socket.socket() as sock:
            sock.bind(('127.0.0.1',0))
            return sock.getsockname()[1]

    def check(self,ready=False):
        before = {str(file.relative_to(self.root)):file.read_bytes() for file in self.root.rglob('*') if file.is_file()}
        reply = subprocess.run(['powershell.exe','-NoProfile','-ExecutionPolicy','Bypass','-File',str(self.root/SCRIPT),'-Preflight'],capture_output=True,text=True,encoding='utf-8',errors='replace',timeout=30)
        after = {str(file.relative_to(self.root)):file.read_bytes() for file in self.root.rglob('*') if file.is_file()}
        self.assertEqual(before,after,'Preflight must not change files')
        self.assertIn(SUMMARY,reply.stdout,'Collect findings instead of stopping at first error')
        self.assertNotIn(SECRET,reply.stdout+reply.stderr)
        self.assertEqual(reply.returncode==0,ready,reply.stdout+reply.stderr)
        return reply.stdout

    def test_ready_external_and_no_global_packages(self):
        self.check(ready=True)
        vendor=self.root/RUNTIME/VENDOR
        code="import pathlib,runpy,sys; sys.path.insert(0,sys.argv[1]); module=runpy.run_path(sys.argv[2],run_name='probe'); library=module['urllib3']; assert pathlib.Path(library.__file__).resolve().is_relative_to(pathlib.Path(sys.argv[3]).resolve()); assert library.__version__=='2.8.0'; print('PRIVATE_IMPORT_OK')"
        result=subprocess.run([str(self.python),'-I','-S','-B','-c',code,str(self.root/RUNTIME),str(self.root/RUNTIME/PROXY),str(vendor)],capture_output=True,text=True,timeout=15)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertIn('PRIVATE_IMPORT_OK',result.stdout)

    def test_runtime_prepare_without_pip(self):
        # The fresh venv has no pip. Complete runtime preparation must only
        # inspect its bundled private dependency, without trying a download.
        environment=dict(os.environ,PIP_NO_INDEX='1',PYTHONIOENCODING='utf-8')
        reply=subprocess.run(['powershell.exe','-NoProfile','-ExecutionPolicy','Bypass','-File',str(self.root/SCRIPT),'-Prepare'],env=environment,capture_output=True,text=True,encoding='utf-8',errors='replace',timeout=30)
        self.assertEqual(reply.returncode,0,reply.stdout+reply.stderr)
        self.assertTrue((self.root/RUNTIME/VENDOR/'urllib3/__init__.py').is_file())
        self.assertNotIn(SECRET,reply.stdout+reply.stderr)

    def test_missing_and_malformed_configuration(self):
        config=self.root/CONFIG_DIR/CONFIG
        config.unlink()
        self.check()
        for content in ('{broken '+SECRET,'null','[]','{"bridge_port":true}'):
            with self.subTest(content_type=content[:8]):
                config.write_text(content,encoding='utf-8')
                self.check()

    def test_invalid_python_and_missing_bridge_path(self):
        path=self.root/CONFIG_DIR/CONFIG
        self.config['python_exe']=str(self.root/'missing-python.exe')
        path.write_text(json.dumps(self.config),encoding='utf-8')
        self.check()
        self.config['python_exe']=str(self.python)
        self.config['bridge_exe']=str(self.root/'missing-bridge.exe')
        path.write_text(json.dumps(self.config),encoding='utf-8')
        self.check()

    def test_proxy_conflict_and_cloudflare_missing_files(self):
        path=self.root/CONFIG_DIR/CONFIG
        with socket.socket() as sock:
            sock.bind(('127.0.0.1',0));sock.listen()
            self.config['proxy_port']=sock.getsockname()[1]
            path.write_text(json.dumps(self.config),encoding='utf-8')
            self.check()
        self.config.update(proxy_port=self.free_port(),tunnel_mode='cloudflare',cloudflared_exe=str(self.root/'missing-cloudflared.exe'))
        path.write_text(json.dumps(self.config),encoding='utf-8')
        self.check()
        self.config['cloudflared_exe']=str(self.python)
        path.write_text(json.dumps(self.config),encoding='utf-8')
        (self.root/CONFIG_DIR/TOKEN).write_text(SECRET,encoding='utf-8')
        self.check(ready=True)  # File/format readiness only; no connector started.

    def test_missing_private_dependency_cannot_fall_back_to_global(self):
        vendor=self.root/RUNTIME/VENDOR
        vendor.rename(vendor.with_name(VENDOR+'-disabled'))
        self.check()
        global_dir=self.base/'fake-global'
        (global_dir/'urllib3').mkdir(parents=True,exist_ok=True)
        (global_dir/'urllib3/__init__.py').write_text("raise RuntimeError('GLOBAL_DEPENDENCY_USED')",encoding='utf-8')
        environment=dict(os.environ,PYTHONPATH=str(global_dir),PYTHONIOENCODING='utf-8')
        result=subprocess.run([str(self.python),'-B',str(self.root/RUNTIME/PROXY)],env=environment,capture_output=True,text=True,encoding='utf-8',timeout=15)
        self.assertNotEqual(result.returncode,0)
        self.assertIn(PRIVATE_ERROR,result.stderr)
        self.assertNotIn('GLOBAL_DEPENDENCY_USED',result.stderr)


if __name__=='__main__': unittest.main(verbosity=2)
