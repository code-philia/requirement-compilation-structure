"""Editable authentication starter and navigation guidance; source requirements remain authoritative."""
from copy import deepcopy
import hashlib
import json
import secrets
from pathlib import Path

from infrastructure.stages.requirements.data import source_data_records
from infrastructure.utils.files import save_json

ENTITIES = {'auth_account', 'auth_session'}
POLICY = """template_auth is an EDITABLE INITIAL REFERENCE, not a mandatory authentication contract.
Requirements, ER and source account facts take precedence over every example name, table,
field, endpoint, login identifier, role, user type, page and route in this reference.
Reuse working mechanics where appropriate; adapt or replace them when source evidence requires it.
Account credentials, identities and memberships come from this application's source data, not a
fixed account list. The initial bootstrap covers conventional test-account SEED records only;
other source shapes must be interpreted semantically against requirements and the final schema.

DATABASE DESIGN: consider reference_schema as examples, not preinstalled/reserved entities.
Choose ONE coherent canonical credential/session model, including source ER user tables if
appropriate. Include the chosen auth persistence in the final schema. Do not retain a duplicate
credential store just to satisfy the starter template. Model roles, profiles and memberships
from source evidence. Business foreign keys must target the chosen canonical identity model.
DATABASE IMPLEMENTATION: SQL and the starter backend/src/auth/initialize.ts, bootstrap.ts and runtime.ts must agree
with that final schema. Adapt bootstrap columns, account IDs, SQL queries and initialization
ordering together; do not silently initialize an undeclared fallback auth table. Source credentials
must remain usable, hashed appropriately, with source-required memberships initialized consistently.
BACKEND: design before implementation. Inspect actual auth code, not just these initial API examples.
You may edit app.ts, auth/, public registration extensions, guards and session handlers. Keep one
coherent authentication path and propagate interface changes to callers. Login verifies identity;
resolve business scope separately unless source explicitly requires a login-context selection.
When protected_api.enabled, use createProtectedApi(app, connection) from its helper file.
api.get/post/put/patch/delete(path, handler) supplies the trusted {principal} and requires
login. Resource/action restrictions use api.authorized(method, path, policy, handler),
which resolves the shared authorization policy first and passes {principal, scope} only
when allowed. Apply that scope in actual queries/commands. This helper is plumbing,
not an authorization engine: implement/reuse policy.resolve from database_design.authorization.
Never replace a required authorization call with a session-only route. Public endpoints
go in backend/src/auth-extensions.ts, mounted before the default business session guard,
only when source explicitly requires anonymous access. Do not remove the guard globally.
Session/account queries remain adaptable to the canonical source schema; helper interfaces
do not impose business tables, role names, organization fields or a permissions store.
FRONTEND: design before implementation, then use the supplied tests. You may edit App.tsx, main.tsx,
auth/, labels, shell and routes. Start with application.tsx/pages/ for normal additions; change
entry composition when needed. Inspect actual backend contracts rather than assuming example URLs.

NAVIGATION GUIDANCE: restore the session before choosing authenticated vs anonymous views; login
returns to a safe internal destination or the source-defined homepage; signed-in users should not
see a login form unconditionally at the root. Preserve deep links, expiry and logout behavior.
Avoid nested routers, inconsistent session stores and redirect loops. Show retry on restore network
failure; a business permission denial should not automatically log the user out. Apply these rules
to the source-defined public/private pages; do not force authentication on an explicitly public app.
These are implementation guidance, not rigid schema/route validation gates."""


def installed(output):
    output = Path(output)
    backend, frontend = output/'backend/src/app.ts', output/'frontend/src/App.tsx'
    return (backend.is_file() and frontend.is_file()
        and 'registerAuthRoutes' in backend.read_text(encoding='utf-8-sig')
        and 'ApplicationRoot' in frontend.read_text(encoding='utf-8-sig'))


def contract(output):
    path = Path(output)/'.arc/auth_contract.json'
    if path.is_file():
        value = json.loads(path.read_text())
        # Never revive an older immutable policy when continuing an earlier output.
        return {**value, 'version':3, 'reference_only':True, 'editable':True, 'policy':POLICY,
            'protected_api':protected_api_contract(output),
            'authority':'Current requirements and actual implementation override these starter examples.'}
    return {**base_contract(), 'protected_api':protected_api_contract(output)} if installed(output) else {'enabled': False, 'reference_only': True}


def protected_api_contract(output=None):
    files = ['backend/src/api/protected.ts', 'backend/src/auth/authorization.ts']
    if output is not None and not all((Path(output)/path).is_file() for path in files):
        return {'enabled':False, 'instruction':'Older output: inspect actual session helpers; do not import absent template files.'}
    return {'enabled':True, 'helper':files[0], 'authorization_protocol':files[1],
        'factory':'createProtectedApi(app, connection)',
        'session_example':"api.get('/api/account', (_req, res, {principal}) => { res.json({id: principal.id}); });",
        'authorized_example':"api.authorized('get', '/api/<resource>', {resource: '<source resource>', action: '<source action>', resolve: authorize}, async (req, res, {principal, scope}) => { res.json(await repository.list({principal, scope, query: req.query})); });",
        'resolver':'Implement authorize/repository from the DB handoff. Resolver returns {allowed:true, scope} or {allowed:false}; scope type and predicates are application-defined. No default grants or business policy table is supplied.',
        'public_entry':'backend/src/auth-extensions.ts: registerPublicApis(app, connection)',
        'default_boundary':'app.ts session guard protects business /api routes; login and explicit public extensions mount first.'}


def base_contract():
    return {'enabled':True, 'version':3, 'reference_only':True, 'editable':True, 'policy':POLICY,
        'protected_api':protected_api_contract(),
        'authority':'Current requirements and actual implementation override these starter examples.',
        'request_session_read':['auth_session.account_id','auth_session.csrf_token','auth_session.token_hash',
            'auth_session.expires_at','auth_account.id','auth_account.enabled','auth_account.username',
            'auth_account.display_name','auth_account.bindings_json'],
        'reference_schema':schema_entities(),
        'tables':sorted(ENTITIES),
        'api': {'login':{'method':'POST','path':'/api/auth/login','body':{'username':'string','password':'string'}},
            'me':{'method':'GET','path':'/api/auth/me'},'logout':{'method':'POST','path':'/api/auth/logout'}},
        'response':{'user':{'id':'auth account ID','username':'string','displayName':'string','roles':'string[]','bindings':'source role bindings'},'csrfToken':'string'},
        'backend_helpers':'backend/src/auth/runtime.ts: authenticatedPrincipal(response), requireSession(connection), hashPassword(password)',
        'frontend_helpers':'frontend/src/auth/SessionProvider.tsx: useSession(); frontend/src/auth/client.ts: apiRequest<T>(path, options)',
        'extension_files':['frontend/src/application.tsx','frontend/src/pages/HomePage.tsx','frontend/src/public-routes.tsx','frontend/src/auth-options.ts','backend/src/api/register.ts','backend/src/auth-extensions.ts'],
        'routing':{'anonymous':'/login; preserve internal destination','authenticated_login':'destination or /','authenticated_root':'application homepage','expired':'/login','restore_error':'retry; preserve server session'},
        'bootstrap_accounts':[]}


def publish(output, raw):
    """Seed the initial reference once; later agents may adapt it without being overwritten."""
    output=Path(output)
    if not installed(output) or (output/'.arc/auth_contract.json').is_file():
        return []
    target=output/'backend/src/auth/bootstrap.ts'
    try:
        previous=json.loads(target.read_text().partition(' = ')[2].strip().removesuffix(';'))
    except (ValueError, IndexError):
        previous=[]
    old={item['username']:item for item in previous}
    accounts={}
    unresolved=[]
    conflicts=set()
    for row in source_data_records(raw):
        if row.get('entity')!='test account' or row.get('lifecycle')!='SEED':
            continue
        properties=row.get('properties',{})
        username,password=properties.get('username'),properties.get('password')
        if not isinstance(username,str) or not username.strip() or not isinstance(password,str) or not password:
            unresolved.append({'id':row.get('id'),'reason':'Resolve source login identifier/credential fields against requirements; conventional username/password are not both present.'})
            continue
        username=username.strip()
        if len(username)>256 or len(password)>1024:
            unresolved.append({'id':row.get('id'),'reason':'Adapt starter login field limits to source account facts.'})
            continue
        if username in conflicts:
            unresolved.append({'id':row.get('id'),'reason':'Resolve conflicting credentials for this source identity before seeding.'})
            continue
        if username in accounts:
            # Multiple evidence records may name one account, but cannot disagree on credentials.
            current=accounts[username]
            salt=current['passwordHash'].split('$')[1]
            expected='scrypt$'+salt+'$'+hashlib.scrypt(password.encode(),salt=bytes.fromhex(salt),n=16384,r=8,p=1,dklen=64).hex()
            if expected!=current['passwordHash']:
                accounts.pop(username)
                conflicts.add(username)
                unresolved.append({'id':row.get('id'),'username':username,'reason':'Multiple source records disagree on credentials; resolve from source evidence rather than choosing one.'})
                continue
            roles=properties.get('roles',[])
            for binding in roles if isinstance(roles,list) else [roles]:
                if binding not in current['bindings']: current['bindings'].append(binding)
            continue
        value=old.get(username,{}).get('passwordHash','')
        parts=value.split('$')
        salt=parts[1] if len(parts)==3 and parts[0]=='scrypt' and len(parts[1])==32 else secrets.token_hex(16)
        try: salt_bytes=bytes.fromhex(salt)
        except ValueError: salt_bytes=secrets.token_bytes(16); salt=salt_bytes.hex()
        hashed='scrypt$'+salt+'$'+hashlib.scrypt(password.encode(),salt=salt_bytes,n=16384,r=8,p=1,dklen=64).hex()
        bindings=properties.get('roles',[])
        accounts[username]={'id':'auth_'+hashlib.sha256(username.encode()).hexdigest()[:24], 'username':username,
            'displayName':str(properties.get('displayName') or properties.get('display_name') or username),
            'passwordHash':hashed,'bindings':bindings if isinstance(bindings,list) else [bindings]}
    values=list(accounts.values())
    target.write_text('''// Editable initial source-account bootstrap. Passwords are hashed; no plaintext credentials.
export const bootstrapAccounts: readonly {id:string; username:string; displayName:string; passwordHash:string; bindings:unknown[]}[] = '''+json.dumps(values,ensure_ascii=False,indent=2)+';\n')
    value=base_contract()
    value['accounts_requiring_interpretation']=unresolved
    value['bootstrap_accounts']=[{key:record[key] for key in ('id','username','displayName','bindings')} for record in values]
    save_json(output/'.arc/auth_contract.json',value)
    return ['backend/src/auth/bootstrap.ts','.arc/auth_contract.json']


def schema_entities():
    def field(name, kind='string', pk=False, unique=False, ref=None):
        return {'description':name,'type':kind,'sqlite_type':'INTEGER' if kind=='integer' else 'TEXT',
            'nullable':False,'primary_key':pk,'unique':unique,'references':ref,'constraints':[]}
    definitions={
        'auth_account':{'id':field('Template account ID',pk=True),'username':field('Login username',unique=True),
            'display_name':field('Display name'),'password_hash':field('scrypt password hash'),
            'bindings_json':field('Source identity bindings','json'),'enabled':field('Enabled flag','integer'),
            'created_at':field('Epoch milliseconds','integer')},
        'auth_session':{'token_hash':field('SHA256 of session cookie',pk=True),
            'account_id':field('Template account ID',ref='auth_account.id'),'csrf_token':field('Session CSRF token'),
            'created_at':field('Epoch milliseconds','integer'),'expires_at':field('Epoch milliseconds','integer')}}
    return {name:{'origin':'auth_reference','description':'Editable authentication starter; adapt to requirements and canonical ER',
        'fields':deepcopy(fields),'unique_constraints':[]} for name,fields in definitions.items()}
