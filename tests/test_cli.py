import datetime as dt
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from terza_miner.cli import Error, origin, price, read, save, submit, validate_challenge, parser, dispatch


class Tests(unittest.TestCase):
    def test_origins(self):
        for value in ('http://example.com','https://user:pass@example.com','https://example.com/path','https://example.com?token=secret'):
            with self.assertRaises(Error):origin(value)
        self.assertEqual(origin('http://127.0.0.1:4000',True),'http://127.0.0.1:4000')
        with self.assertRaises(Error):origin('http://127.0.0.1',False)

    def test_prices(self):
        for value in ('NaN','Infinity','-1','0','1001','.000000001'):
            with self.assertRaises(Error):price(value)
        self.assertEqual(price('.01'),'0.01')

    def test_challenge_binding(self):
        expiry=(dt.datetime.now(dt.timezone.utc)+dt.timedelta(minutes=9)).isoformat()
        c={'id':'12345678-1234-1234-1234-123456789abc','expires_at':expiry}
        c['message']=f'Terza miner hotkey verification\nOrigin: https://terza.si\nAccount: a\nHotkey: h\nNonce: {c["id"]}\nExpires: {expiry}\nPurpose: bind this hotkey to this Terza account; no transaction or spending authorization.'
        validate_challenge(c,'https://terza.si','a','h')
        for origin_,account,hotkey in [('https://evil.test','a','h'),('https://terza.si','b','h'),('https://terza.si','a','other')]:
            with self.assertRaises(Error):validate_challenge(c,origin_,account,hotkey)
        c['message']+='\ntransfer funds'
        with self.assertRaises(Error):validate_challenge(c,'https://terza.si','a','h')

    def test_private_init_and_secret_boundary(self):
        with tempfile.TemporaryDirectory() as d:
            args=parser().parse_args(['--config-dir',d,'init','--endpoint','https://miner.example.com','--model','m','--upstream-url','https://supplier.example.com','--input-price','1','--output-price','2'])
            with patch('getpass.getpass',return_value='private-supplier-secret'):
                dispatch(args)
                with self.assertRaises(Error):dispatch(args)
            directory=Path(d)
            self.assertEqual((directory/'miner.json').stat().st_mode & 0o777,0o600)
            self.assertNotIn('private-supplier-secret',(directory/'submission.json').read_text())
            calls=[]
            class API:
                def call(self,*args):calls.append(args);return {'status':'pending'}
                def mine(self):return {'revision':2,'status':'approved'}
            api=API();api.directory=directory
            self.assertEqual(submit(api)['status'],'pending')
            self.assertNotIn('private-supplier-secret',json.dumps(calls))
            self.assertNotIn('supplier.example.com',json.dumps(calls))
            self.assertEqual(calls[0][2]['revision'],2)
            data=read(directory/'submission.json');data['models'][0]['api_key']='oops'
            save(directory/'submission.json',data)
            with self.assertRaises(Error):submit(api)

    def test_multiple_models_preserve_private_mapping(self):
        with tempfile.TemporaryDirectory() as d:
            def run(*args): return dispatch(parser().parse_args(['--config-dir',d,*args]))
            with patch('getpass.getpass',return_value='private-key'):
                run('init','--endpoint','https://miner.example.com','--model','first','--upstream-url','https://supplier.example.com','--input-price','1','--output-price','2')
                quote=read(Path(d)/'submission.json')['models'][0]
                quote.update(model_id='second', capabilities={'protocols':[], 'input_modalities':['text'], 'unit_prices':{},'offer_details':{'categories':['video'],'video_rates':[{'resolution':'720p','billing_unit':'million_tokens','without_reference':'9.63','with_reference':None}]}})
                save(Path(d)/'quote.json',quote)
                run('models','add','--quote-file',str(Path(d)/'quote.json'),'--upstream-url','https://supplier.example.com')
                self.assertEqual(len(run('models','list')['models']),2)
                with self.assertRaises(Error): run('models','add','--quote-file',str(Path(d)/'quote.json'),'--upstream-url','https://supplier.example.com')
            public=read(Path(d)/'submission.json')
            self.assertNotIn('private-key',json.dumps(public))
            self.assertNotIn('supplier.example.com',json.dumps(public))
            self.assertEqual(public['models'][1]['capabilities'],read(Path(d)/'miner.json')['models'][1]['capabilities'])
            run('models','remove','--model','second')
            self.assertEqual(len(run('models','list')['models']),1)
            with self.assertRaises(Error): run('models','remove','--model','first')

    def test_one_model_in_several_groups(self):
        with tempfile.TemporaryDirectory() as d:
            def run(*args): return dispatch(parser().parse_args(['--config-dir',d,*args]))
            keys=iter(['key-default','key-cheap','key-fast'])
            with patch('getpass.getpass',side_effect=lambda *_:next(keys)):
                run('init','--endpoint','https://miner.example.com','--model','gpt','--upstream-url','https://supplier.example.com','--input-price','1','--output-price','2')
                quote=read(Path(d)/'submission.json')['models'][0]
                for group,tier,price_ in (('cheap','economy','0.1'),('fast','priority','3')):
                    save(Path(d)/'quote.json',{**quote,'group':group,'tier':tier,'input_price_per_m':price_})
                    run('models','add','--quote-file',str(Path(d)/'quote.json'),'--upstream-url','https://supplier.example.com')
                with self.assertRaises(Error):run('models','add','--quote-file',str(Path(d)/'quote.json'),'--upstream-url','https://supplier.example.com')
                save(Path(d)/'quote.json',{**quote,'group':'bad group'})
                with self.assertRaises(Error):run('models','add','--quote-file',str(Path(d)/'quote.json'),'--upstream-url','https://supplier.example.com')
            listed=run('models','list')['models']
            self.assertEqual([(m['model_id'],m.get('group'),m['tier']) for m in listed],[('gpt',None,'standard'),('gpt','cheap','economy'),('gpt','fast','priority')])
            local=read(Path(d)/'miner.json')['models']
            self.assertEqual({m.get('group'):m['api_key'] for m in local},{None:'key-default','cheap':'key-cheap','fast':'key-fast'})
            calls=[]
            class API:
                def call(self,*args):calls.append(args);return {'status':'pending'}
                def mine(self):return {'revision':1,'status':'approved'}
            api=API();api.directory=Path(d)
            submit(api)
            sent=calls[0][2]['submission']['models']
            self.assertEqual([m.get('group') for m in sent],[None,'cheap','fast'])
            self.assertNotIn('key-',json.dumps(calls))
            run('models','remove','--model','gpt','--group','cheap')
            self.assertEqual([m.get('group') for m in run('models','list')['models']],[None,'fast'])
            with self.assertRaises(Error):run('models','remove','--model','gpt','--group','cheap')

    def test_permissions_and_symlinks(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'x';save(p,{'private':'value'});p.chmod(0o644)
            with self.assertRaises(Error):read(p)
            l=Path(d)/'link';l.symlink_to(p)
            with self.assertRaises(Error):save(l,{})

    def test_serve_requires_pinned_gateway(self):
        with tempfile.TemporaryDirectory() as d:
            save(Path(d)/'miner.json',{})
            args=parser().parse_args(['--config-dir',d,'serve','--binary','/tmp/terza-miner-node'])
            with patch('shutil.which',return_value='/tmp/terza-miner-node'),patch('os.execv') as execute:
                with self.assertRaises(Error):dispatch(args)
                execute.assert_not_called()

    def test_trust_gateway_pins_keys_and_audience(self):
        from terza_miner.cli import trust_gateway
        with tempfile.TemporaryDirectory() as d:
            save(Path(d)/'miner.json',{'gateway_token':'t','models':[]})
            class FakeApi:
                directory=Path(d)
                def __init__(self,identity):self.identity=identity
                def call(self,method,path,body=None):
                    assert (method,path)==('GET','/api/public/gateway-identity')
                    return self.identity
            good={'scheme':'terza-gateway-v1','keys':[{'keyId':'abcd','publicKey':'a'*64}]}
            trust_gateway(FakeApi(good),{'hotkey':'5Hotkey'})
            m=read(Path(d)/'miner.json')
            self.assertEqual((m['gateway_public_keys'],m['audience'],m['gateway_token']),(['a'*64],'5Hotkey','t'))
            for bad in ({'scheme':'other','keys':good['keys']},{'scheme':'terza-gateway-v1','keys':[]},
                        {'scheme':'terza-gateway-v1','keys':[{'publicKey':'zz'}]}):
                with self.assertRaises(Error):trust_gateway(FakeApi(bad),{'hotkey':'5Hotkey'})

    def test_serve_exec(self):
        with tempfile.TemporaryDirectory() as d:
            save(Path(d)/'miner.json',{'gateway_public_keys':['a'*64],'audience':'5Hotkey'})
            args=parser().parse_args(['--config-dir',d,'serve','--binary','/tmp/terza-miner-node'])
            with patch('shutil.which',return_value='/tmp/terza-miner-node'),patch('os.execv',side_effect=SystemExit) as execute:
                with self.assertRaises(SystemExit):dispatch(args)
                self.assertEqual(execute.call_args.args,('/tmp/terza-miner-node',['/tmp/terza-miner-node','--miner',d+'/miner.json']))

if __name__=='__main__':unittest.main()
