import argparse
import datetime as dt
from decimal import Decimal, InvalidOperation
import getpass
import http.cookiejar
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import sys
import tempfile
import urllib.error
import urllib.request
from urllib.parse import urlsplit


USER_AGENT = 'terza-miner/0.1.0'


class Error(Exception):
    pass


def origin(value, loopback=False):
    u = urlsplit(value)
    if not u.hostname or u.username or u.password or u.query or u.fragment or u.path not in ('', '/'):
        raise Error('Use an origin without credentials, path, query or fragment.')
    local = False
    try:
        local = ipaddress.ip_address(u.hostname).is_loopback
    except ValueError:
        pass
    if u.scheme != 'https' and not (loopback and local and u.scheme == 'http'):
        raise Error('HTTPS is required; local testing permits explicit loopback HTTP.')
    return value.rstrip('/')


def read(path):
    p = Path(path)
    if p.is_symlink() or p.stat().st_mode & 0o077:
        raise Error('Private files must not be symlinks and must have mode 0600.')
    return json.loads(p.read_text())


def save(path, value):
    p = Path(path)
    if p.is_symlink():
        raise Error('Refusing symlink destination.')
    fd, name = tempfile.mkstemp(dir=p.parent, prefix='.terza-')
    try:
        with os.fdopen(fd, 'w') as f:
            json.dump(value, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, p)
    finally:
        if os.path.exists(name):
            os.unlink(name)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise Error('Redirect refused; use the final API origin.')


class API:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.config = read(self.directory / 'cli.json')
        self.base = origin(self.config['api'], loopback=True)
        self.cookies = http.cookiejar.CookieJar()
        self.session_path = self.directory / 'session.json'
        if self.session_path.exists():
            state = read(self.session_path)
            if state['origin'] != self.base:
                raise Error('Saved session belongs to another API origin; log out first.')
            for cookie in state['cookies']:
                self.cookies.set_cookie(http.cookiejar.Cookie(**cookie))
        self.client = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect(),
                                                 urllib.request.HTTPCookieProcessor(self.cookies))

    def call(self, method, path, body=None):
        if not path.startswith('/api/') or '?' in path:
            raise Error('Invalid API path.')
        req = urllib.request.Request(self.base + path, method=method,
              data=None if body is None else json.dumps(body).encode(),
              headers={'Origin':self.base, 'Content-Type':'application/json','Accept':'application/json',
                       # Cloudflare blocks Python's default urllib user agent.
                       'User-Agent':USER_AGENT})
        try:
            with self.client.open(req, timeout=30) as response:
                data = response.read(1_048_577)
                if len(data) > 1_048_576:
                    raise Error('API response too large.')
                return json.loads(data) if data else {}
        except urllib.error.HTTPError as e:
            # Do not display arbitrary upstream bodies or echo credentials.
            messages = {401:'Session expired or invalid credentials; run login.',
                        403:'Access denied or Origin rejected.',409:'Application changed or hotkey is already bound; inspect status.',
                        429:'Rate limited; wait before retrying.',400:'Request rejected; check your invitation, model fields, quotes and public HTTPS endpoint.'}
            raise Error(messages.get(e.code, f'API request failed (HTTP {e.code}).')) from None
        except urllib.error.URLError:
            raise Error('Cannot connect to the API origin.') from None

    def persist_session(self):
        fields = ('version','name','value','port','port_specified','domain','domain_specified',
                  'domain_initial_dot','path','path_specified','secure','expires','discard',
                  'comment','comment_url','rfc2109')
        cookies = [{**{k:getattr(c,k) for k in fields},'rest':c._rest} for c in self.cookies]
        save(self.session_path, {'origin':self.base,'cookies':cookies})

    def mine(self):
        rows = self.call('GET','/api/miner')['miners']
        if len(rows) > 1:
            raise Error('Unexpected multiple miner bindings.')
        return rows[0] if rows else None


def price(value):
    try:
        d = Decimal(value)
        if not d.is_finite() or not 0 < d <= 1000 or d.as_tuple().exponent < -8:
            raise InvalidOperation()
        return str(d)
    except (InvalidOperation, ValueError):
        raise Error('Text-model prices must be >0 and <=1000 USD/M tokens, up to 8 decimals.') from None


GROUP = re.compile(r'[A-Za-z0-9._\-]{1,64}')
TIERS = ('economy','standard','priority')
QUOTE_FIELDS = {'model_id','display_name','family','input_price_per_m','output_price_per_m',
                'max_input_tokens','max_output_tokens','quote_valid_until','capabilities','group','tier'}


def ident(model):
    """A quote is identified by its model and optional group; one model may be quoted once per group."""
    return (model['model_id'], model.get('group'))


def check_group_tier(model):
    if 'group' in model and not (isinstance(model['group'],str) and GROUP.fullmatch(model['group'])):
        raise Error("Group names use 1-64 letters, digits, '-', '_' or '.'.")
    if 'tier' in model and model['tier'] not in TIERS:
        raise Error('Tier must be economy, standard or priority.')


def initialize(args, directory):
    api = origin(args.api, loopback=True)
    endpoint = origin(args.endpoint)
    if urlsplit(endpoint).port not in (None,443):
        raise Error('Public miner endpoint must use HTTPS port 443.')
    upstream = origin(args.upstream_url, loopback=True)
    if not re.fullmatch(r'[A-Za-z0-9_/.:\-]{1,120}',args.model):
        raise Error('Invalid model ID.')
    input_price, output_price = price(args.input_price), price(args.output_price)
    if any((directory / f).exists() for f in ('cli.json','miner.json','submission.json','session.json')):
        raise Error('Existing configuration will not be overwritten.')
    key = getpass.getpass('Miner-owned upstream API key (hidden): ')
    if not key.strip():
        raise Error('An upstream API key is required.')
    expiry = (dt.datetime.now(dt.timezone.utc)+dt.timedelta(days=7)).isoformat()
    save(directory/'miner.json', {'bind':'127.0.0.1:19190','gateway_token':secrets.token_urlsafe(48),
        'models':[{'miner_id':'local-miner','model_id':args.model,'upstream_model':args.upstream_model or args.model,
                   'upstream_base_url':upstream,'api_key':key}]})
    save(directory/'submission.json', {'endpoint':endpoint,'models':[{
        'model_id':args.model,'display_name':args.model,'family':'other',
        'input_price_per_m':input_price,'output_price_per_m':output_price,
        'max_input_tokens':2048,'max_output_tokens':1024,'quote_valid_until':expiry}]})
    save(directory/'cli.json',{'api':api,'wallet_name':args.wallet_name,'wallet_hotkey':args.hotkey,
                              'wallet_path':str(Path(args.wallet_path).expanduser())})
    return {'status':'initialized','directory':str(directory), 'next':'Start serve, configure public HTTPS, then login and apply. Chain registration is separate.'}


def validate_challenge(challenge, base, account, hotkey):
    expiry = dt.datetime.fromisoformat(challenge['expires_at'].replace('Z','+00:00'))
    remaining = (expiry-dt.datetime.now(dt.timezone.utc)).total_seconds()
    if not 0 < remaining <= 660 or not re.fullmatch(r'[0-9a-f\-]{36}',challenge['id']):
        raise Error('Expired or invalid signing challenge.')
    lines = challenge['message'].split('\n')
    if len(lines) != 7 or lines[:5] != [
        'Terza miner hotkey verification', f'Origin: {base}', f'Account: {account}',
        f'Hotkey: {hotkey}', f'Nonce: {challenge["id"]}']:
        raise Error('Challenge does not match this origin, account and hotkey.')
    if not lines[5].startswith('Expires: ') or dt.datetime.fromisoformat(lines[5][9:].replace('Z','+00:00')) != expiry:
        raise Error('Challenge expiry mismatch.')
    if lines[6] != 'Purpose: bind this hotkey to this Terza account; no transaction or spending authorization.':
        raise Error('Refusing unexpected signing purpose.')


def apply(api):
    existing = api.mine()
    from bittensor.wallet import Wallet
    cfg = api.config
    wallet = Wallet(name=cfg['wallet_name'],hotkey=cfg['wallet_hotkey'],path=cfg['wallet_path'])
    password = getpass.getpass('Hotkey file password (hidden): ')
    key = wallet.hotkey_file.get_keypair(password=password)
    if key.crypto_type not in (0,1):
        raise Error('Only ed25519/sr25519 hotkeys are supported.')
    if existing is not None and existing['hotkey'] != key.ss58_address:
        raise Error('Configured wallet does not match the existing miner binding.')
    if existing is None:
        account = api.call('GET','/api/auth/me')['id']
        invite = getpass.getpass('Miner invitation code (hidden): ').strip()
        if not invite:
            raise Error('Miner registration is invitation-only.')
        ch = api.call('POST','/api/miner/challenge',{'hotkey':key.ss58_address,'invite_code':invite})
        validate_challenge(ch,api.base,account,key.ss58_address)
        api.call('POST','/api/miner/verify',{'challenge_id':ch['id'],
                   'signature':key.sign(ch['message'].encode()).hex(),
                   'crypto':'sr25519' if key.crypto_type==1 else 'ed25519'})
        existing = api.mine()
    # Existing binding never silently replaced; API is authoritative for identity.
    trust_gateway(api, existing)
    return submit(api, existing)


def trust_gateway(api, existing=None):
    """Pin the gateway's signing keys and address signed requests to the bound hotkey."""
    existing = existing or api.mine()
    if existing is None:
        raise Error('No hotkey binding; run apply first.')
    identity = api.call('GET','/api/public/gateway-identity')
    keys = [k.get('publicKey','') for k in identity.get('keys',[])] if isinstance(identity, dict) else []
    if identity.get('scheme') != 'terza-gateway-v1' or not 1 <= len(keys) <= 8 \
            or not all(re.fullmatch(r'[0-9a-f]{64}', k) for k in keys):
        raise Error('Unexpected gateway identity response.')
    miner = read(api.directory/'miner.json')
    miner['gateway_public_keys'] = keys
    miner['audience'] = existing['hotkey']
    save(api.directory/'miner.json', miner)
    return {'status':'gateway_trusted','key_ids':[k.get('keyId') for k in identity['keys']],
            'audience':existing['hotkey'],'next':'Restart serve to load the pinned keys.'}


def submit(api, existing=None):
    existing = existing or api.mine()
    if existing is None:
        raise Error('No hotkey binding; run apply first.')
    if existing['status'] in ('suspended','exited'):
        raise Error('This application cannot be submitted in its current state.')
    miner = read(api.directory/'miner.json')
    submission = read(api.directory/'submission.json')
    # Strict allowlist keeps upstream mappings and supplier keys out of admission requests.
    if set(submission) != {'endpoint','models'}:
        raise Error('submission.json must contain only endpoint and models.')
    if not submission['models'] or any(set(m)-QUOTE_FIELDS for m in submission['models']):
        raise Error('Unexpected submission fields; supplier credentials must stay local.')
    for model in submission['models']:
        check_group_tier(model)
    if len({ident(m) for m in submission['models']}) != len(submission['models']):
        raise Error('Each model can be quoted once per group.')
    local = {ident(m):m for m in miner['models']}
    for model in submission['models']:
        if ident(model) not in local or model.get('capabilities',{}) != local[ident(model)].get('capabilities',{}):
            raise Error('Submitted model, group and capabilities must match the local miner configuration.')
    result = api.call('PUT','/api/miner/submission',{'revision':existing['revision'],
                'submission':submission,'access_token':miner['gateway_token']})
    return {**result,'note':'Submission requires operator review; previous approved supply is no longer active.'}


def manage_models(args, directory):
    submission = read(directory/'submission.json')
    miner = read(directory/'miner.json')
    if args.models_command == 'list':
        return {'models': [{'model_id': m['model_id'], **({'group': m['group']} if 'group' in m else {}),
                            'tier': m.get('tier', 'standard'), 'capabilities': m.get('capabilities', {})} for m in submission['models']]}
    if args.models_command == 'remove':
        if len(submission['models']) <= 1:
            raise Error('Keep at least one model; use pause or exit to stop all supply.')
        target = (args.model, args.group)
        if not any(ident(m) == target for m in submission['models']):
            raise Error('Model and group not found.')
        submission['models'] = [m for m in submission['models'] if ident(m) != target]
        miner['models'] = [m for m in miner['models'] if ident(m) != target]
    else:
        model = read(Path(args.quote_file).expanduser())
        required = QUOTE_FIELDS-{'capabilities','group','tier'}
        if not isinstance(model, dict) or set(model)-QUOTE_FIELDS or not required <= set(model):
            raise Error('Quote file must contain one public model quote, without supplier credentials.')
        if not re.fullmatch(r'[A-Za-z0-9_/.:\-]{1,120}', model['model_id']):
            raise Error('Invalid model ID.')
        check_group_tier(model)
        if len(submission['models']) >= 100 or any(ident(m)==ident(model) for m in submission['models']):
            raise Error('This model and group is already quoted, or the 100-quote limit is reached.')
        upstream = origin(args.upstream_url, loopback=True)
        key = getpass.getpass('Miner-owned upstream API key for this model (hidden): ')
        if not key.strip(): raise Error('An upstream API key is required.')
        miner['models'].append({'miner_id': miner['models'][0]['miner_id'], 'model_id': model['model_id'],
            'upstream_model': args.upstream_model or model['model_id'], 'upstream_base_url': upstream,
            'api_key': key, 'capabilities': model.get('capabilities', {}),
            **({'group': model['group']} if 'group' in model else {})})
        submission['models'].append(model)
    # Local configuration only. Admission requires an explicit apply and fresh review.
    # Save the service map first; a crash cannot publish a route without a service mapping.
    save(directory/'miner.json', miner)
    save(directory/'submission.json', submission)
    return {'status':'draft_saved','model_count':len(submission['models']),
            'next':'Restart your miner to load configuration, then run apply to submit all models for review.'}


def parser():
    p=argparse.ArgumentParser(prog='terza-miner')
    p.add_argument('--config-dir',default='~/.config/terza-miner')
    sub=p.add_subparsers(dest='command',required=True)
    init=sub.add_parser('init')
    init.add_argument('--api',default='https://terza.si')
    for name in ('endpoint','model','upstream-url','input-price','output-price'):
        init.add_argument('--'+name,required=True)
    init.add_argument('--upstream-model')
    init.add_argument('--wallet-name',default='default')
    init.add_argument('--hotkey',default='miner')
    init.add_argument('--wallet-path',default='~/.bittensor/wallets')
    for name in ('login','register'):
        sub.add_parser(name).add_argument('--username',required=True)
    for name in ('logout','apply','trust-gateway','status','pause','resume','exit'):
        cmd=sub.add_parser(name)
        if name=='exit':cmd.add_argument('--yes',action='store_true',required=True,help='Exit is terminal for this account/hotkey binding.')
    sub.add_parser('serve').add_argument('--binary',default='terza-miner-node')
    models=sub.add_parser('models').add_subparsers(dest='models_command',required=True)
    models.add_parser('list')
    remove=models.add_parser('remove')
    remove.add_argument('--model',required=True)
    remove.add_argument('--group',help='Group of the quote to remove (omit for an ungrouped quote).')
    add=models.add_parser('add')
    add.add_argument('--quote-file',required=True)
    add.add_argument('--upstream-url',required=True)
    add.add_argument('--upstream-model')
    quote=sub.add_parser('quote').add_subparsers(dest='quote_command',required=True)
    update=quote.add_parser('update')
    update.add_argument('--model',required=True)
    update.add_argument('--group',help='Group of the quote to update (omit for an ungrouped quote).')
    update.add_argument('--input-price',required=True)
    update.add_argument('--output-price',required=True)
    update.add_argument('--valid-days',type=int,default=7)
    return p


def dispatch(args):
    directory=Path(args.config_dir).expanduser().absolute()
    if directory.is_symlink():raise Error('Configuration directory cannot be a symlink.')
    directory.mkdir(mode=0o700,parents=True,exist_ok=True)
    if directory.stat().st_mode & 0o077:raise Error('Configuration directory must have mode 0700.')
    if args.command=='init':return initialize(args,directory)
    if args.command=='serve':
        miner=read(directory/'miner.json')
        if not miner.get('gateway_public_keys') or not miner.get('audience'):
            raise Error('Gateway keys are not pinned; run login, then apply or trust-gateway.')
        binary=shutil.which(args.binary)
        if not binary:raise Error('terza-miner-node not found on PATH; install the release binary or pass --binary /absolute/path.')
        os.execv(binary,[binary,'--miner',str(directory/'miner.json')])
    if args.command=='models': return manage_models(args,directory)
    api=API(directory)
    if args.command in ('login','register'):
        result=api.call('POST','/api/auth/'+args.command,{'username':args.username,'password':getpass.getpass('Account password (hidden): ')})
        api.persist_session()
        return {'status':'authenticated','account_id':result['id']}
    if args.command=='logout':
        try:api.call('POST','/api/auth/logout',{})
        finally:api.session_path.unlink(missing_ok=True)
        return {'status':'logged_out'}
    if args.command=='status':
        m=api.mine()
        return {'status':'not_applied'} if m is None else {k:m.get(k) for k in ('id','hotkey','status','revision','chain_registration','review_note')}
    if args.command=='apply':return apply(api)
    if args.command=='trust-gateway':return trust_gateway(api)
    if args.command=='quote':
        if not 1<=args.valid_days<=30:raise Error('Quote validity must be 1..30 days.')
        data=read(directory/'submission.json')
        matches=[m for m in data['models'] if ident(m)==(args.model,args.group)]
        if len(matches)!=1:raise Error('Model and group not found, or duplicated, in submission.json.')
        matches[0].update(input_price_per_m=price(args.input_price),output_price_per_m=price(args.output_price),
                          quote_valid_until=(dt.datetime.now(dt.timezone.utc)+dt.timedelta(days=args.valid_days)).isoformat())
        save(directory/'submission.json',data)
        return submit(api)
    miner=api.mine()
    if miner is None:raise Error('No application; run apply first.')
    return api.call('POST','/api/miner/action',{'revision':miner['revision'],'action':args.command})


def main():
    os.umask(0o077)
    args=parser().parse_args()
    try:
        print(json.dumps(dispatch(args),ensure_ascii=False,indent=2))
        return 0
    except KeyboardInterrupt:
        return 130
    except Exception as error:
        # Never print SDK/network/config exceptions that may contain secrets.
        print(str(error) if isinstance(error,Error) else 'Operation failed; check private configuration, wallet and service availability.',file=sys.stderr)
        return 1


if __name__=='__main__':raise SystemExit(main())
