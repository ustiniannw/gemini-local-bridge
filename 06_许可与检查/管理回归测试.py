"""Regression checks in disposable copies; never stop the live deployment."""
import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parent.parent
WORK=ROOT.parent
SENTINEL='private-fixture-value-must-never-be-printed'


class ManagementTests(unittest.TestCase):
    def run_ps(self,script,*flags,input=None):
        result=subprocess.run(['powershell.exe','-NoProfile','-ExecutionPolicy','Bypass','-File',str(script),*flags],
                              input=input,capture_output=True,text=True,encoding='utf-8',errors='replace',timeout=30)
        self.assertNotIn(SENTINEL,result.stdout+result.stderr)
        return result

    def test_management_in_both_editions(self):
        live_ports={port:self.listening(port) for port in (50977,50978)}
        for edition,scriptname,configdir,local,url,token,runtime,settings,proxy,validword,emptyword,invalidword in [
            ('zh','03_启动脚本/启动与检查.ps1','02_配置文件','本机配置.json','Gemini连接地址.txt','隧道密钥.txt','04_运行程序','本机设置.py','MCP兼容代理.py','格式有效','空文件','格式错误'),
        ]:
            with self.subTest(edition=edition),tempfile.TemporaryDirectory(prefix='bridge management 中文 spaces ') as temporary:
                root=Path(temporary)/'package'
                for relative in (scriptname, f'{runtime}/{settings}'):
                    destination=root/relative
                    destination.parent.mkdir(parents=True,exist_ok=True)
                    shutil.copy2(ROOT/relative,destination)
                (root/configdir).mkdir(parents=True,exist_ok=True)
                script=root/scriptname
                config=root/configdir/local
                urlfile=root/configdir/url
                tokenfile=root/configdir/token
                valid={'bridge_port':50977,'proxy_port':50978,'python_exe':sys.executable,'tunnel_mode':'cloudflare'}
                spec=importlib.util.spec_from_file_location('fixture_settings',root/runtime/settings)
                module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)

                # Status/menu/stop must not create or repair configuration.
                for flags in [('-Stop',),('-Status',),('-Menu',)]:
                    reply=self.run_ps(script,*flags,input='2\n5\n0\n' if flags==('-Menu',) else None)
                    self.assertEqual(reply.returncode,0,reply.stderr)
                    self.assertFalse(config.exists())

                proxyfile=root/runtime/proxy
                proxyfile.write_text('import time\ntime.sleep(120)\n',encoding='utf-8')
                otherfile=proxyfile.with_name(proxyfile.name+'.other.py')
                otherfile.write_text('import time\ntime.sleep(120)\n',encoding='utf-8')
                own=subprocess.Popen([sys.executable,'-B',str(proxyfile)],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,stdin=subprocess.DEVNULL)
                other=subprocess.Popen([sys.executable,'-B',str(otherfile)],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,stdin=subprocess.DEVNULL)
                try:
                    config.write_text('{"secret":"'+SENTINEL+'", invalid',encoding='utf-8')
                    broken_before=config.read_bytes()
                    reply=self.run_ps(script,'-Stop')
                    self.assertEqual(reply.returncode,0,reply.stderr)
                    own.wait(timeout=5)
                    self.assertIsNone(other.poll(),'Stop must not match another script with the same prefix')
                    self.assertEqual(config.read_bytes(),broken_before)
                    self.assertEqual(self.run_ps(script,'-Menu',input='2\n5\n0\n').returncode,0)
                    self.assertNotEqual(self.run_ps(script).returncode,0,'Startup must fail on malformed config')
                finally:
                    for process in (own,other):
                        if process.poll() is None: process.terminate()
                        process.wait(timeout=5)

                def set_config(value): config.write_text(json.dumps(value),encoding='utf-8')
                set_config(valid)
                tokenfile.write_text(SENTINEL,encoding='utf-8')
                urlfile.write_text('',encoding='utf-8')
                reply=self.run_ps(script,'-Status')
                self.assertEqual(reply.returncode,0,reply.stderr)
                self.assertIn(emptyword,reply.stdout)
                self.assertEqual(module.inspect_status()['url'],'empty')
                urlfile.write_text('not-https-'+SENTINEL,encoding='utf-8')
                reply=self.run_ps(script,'-Status')
                self.assertIn(invalidword,reply.stdout)
                self.assertEqual(module.inspect_status()['url'],'invalid')
                urlfile.write_text('https://mcp.example.test/gemini-mcp/'+SENTINEL,encoding='utf-8')
                reply=self.run_ps(script,'-Status')
                self.assertIn(validword,reply.stdout)
                self.assertEqual(module.inspect_status()['url'],'valid')
                self.assertEqual(module.inspect_status()['token'],'present')
                for bad in ({'bridge_port':0},{'proxy_port':50977},{'tunnel_mode':'typo'},{'python_exe':[]},{}):
                    set_config(bad if not bad else dict(valid,**bad))
                    self.assertEqual(module.inspect_status()['config'],'invalid')
                for content,expected in [('', 'empty'),('two tokens','invalid')]:
                    tokenfile.write_text(content,encoding='utf-8')
                    self.assertEqual(module.inspect_status()['token'],expected)
                set_config(dict(valid,tunnel_mode='external'))
                self.assertEqual(module.inspect_status()['token'],'not_needed')
                config.write_bytes(b'\xff\xfe\x00')
                self.assertEqual(module.inspect_status()['config'],'invalid')
                self.assertEqual(self.run_ps(script,'-Stop').returncode,0)
        self.assertEqual({port:self.listening(port) for port in live_ports},live_ports,'Live listeners must be preserved')

    @staticmethod
    def listening(port):
        try:
            with socket.create_connection(('127.0.0.1',port),timeout=1): return True
        except OSError: return False


if __name__=='__main__': unittest.main(verbosity=2)
