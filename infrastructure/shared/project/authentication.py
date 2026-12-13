"""Editable authentication starter and navigation guidance; source requirements remain authoritative."""
from copy import deepcopy
import hashlib
import json
import os
import secrets
from pathlib import Path

from infrastructure.stages.requirements.data import source_data_records
from infrastructure.stages.database.fixed_auth import FIXED_AUTH_ENTITIES
from infrastructure.utils.files import save_json

ENTITIES = set(FIXED_AUTH_ENTITIES)
BOOTSTRAP = "backend/src/auth/bootstrap.ts"
MANAGED_BOOTSTRAP = "// Managed predefined-login accounts. Credentials come from source or local bootstrap."
LOCAL_CREDENTIALS = "backend/data/predefined-login.json"
DATABASE_POLICY = """template_auth is an EDITABLE INITIAL REFERENCE, not a mandatory authentication contract.
Requirements, ER and source account facts take precedence over every example name, table,
field, endpoint, login identifier, role, user type, page and route in this reference.
Reuse working mechanics where appropriate; adapt or replace them when source evidence requires it.
The predefined login module owns bootstrap account IDs and password hashes. Use that
inventory for source account profiles and do not generate an alternate password or seed
a competing credential for an account in the inventory.

DATABASE DESIGN: reference_schema describes the starter identity tables inserted during baseline design.
Choose one coherent canonical credential/session model, including source ER user tables if
appropriate. Include the chosen auth persistence in the final schema. Do not retain a duplicate
credential store just to satisfy the starter template. Model roles, profiles and memberships
from source evidence. Business foreign keys must target the chosen canonical identity model.
DATABASE IMPLEMENTATION: SQL and the starter backend/src/auth/initialize.ts, bootstrap.ts and runtime.ts must agree
with that final schema. Adapt bootstrap columns, account IDs, SQL queries and initialization
ordering together; do not silently initialize an undeclared fallback auth table. Source credentials
must remain usable, hashed appropriately, with source-required memberships initialized consistently.
"""

POLICY = DATABASE_POLICY + """BACKEND: design before implementation. Inspect actual auth code, not just these initial API examples.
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
        and 'SessionProvider' in frontend.read_text(encoding='utf-8-sig'))


def contract(output):
    path = Path(output)/'.arc/auth_contract.json'
    if path.is_file():
        value = json.loads(path.read_text())
        if not value.get('predefined_login', value.get('enabled', True)):
            return value
        # Never revive an older immutable policy when continuing an earlier output.
        return {**value, 'version':3, 'reference_only':True, 'editable':True, 'policy':POLICY,
            'protected_api':protected_api_contract(output),
            'authority':'Current requirements and actual implementation override these starter examples.'}
    return {**base_contract(), 'protected_api':protected_api_contract(output)} if installed(output) else {'enabled': False, 'reference_only': True}


def ensure_login_mode(output, enabled):
    """Do not overlay a different starter on top of generated application files."""
    config = Path(output) / ".arc/auth_contract.json"
    if config.is_file():
        value = json.loads(config.read_text(encoding="utf-8"))
        previous = value.get("predefined_login", value.get("enabled", True))
    elif installed(output):
        previous = True
    else:
        return
    if previous != enabled:
        raise ValueError("Changing predefined_login requires a fresh output directory")


def is_managed_bootstrap(output, relative):
    path = Path(output) / relative
    if relative != BOOTSTRAP or not path.is_file():
        return False
    with path.open(encoding="utf-8") as stream:
        return stream.readline().rstrip() == MANAGED_BOOTSTRAP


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


def database_auth_context(auth, *, baseline=False):
    """Supply only identity storage and bootstrap facts to database tasks."""
    keys = ("enabled", "predefined_login", "editable", "bootstrap_accounts", "backend_helpers",
            "request_session_read", "tables")
    context = {key: auth[key] for key in keys if key in auth}
    if baseline and auth["enabled"]:
        context["reference_schema"] = auth.get("reference_schema", {})
        context["policy"] = DATABASE_POLICY
    return context


def base_contract():
    return {'enabled':True, 'predefined_login':True, 'version':3, 'reference_only':True, 'editable':True, 'policy':POLICY,
        'protected_api':protected_api_contract(),
        'authority':'Current requirements and actual implementation override these starter examples.',
        'request_session_read':['user_session.user_id','user_session.token','user_session.expires_at',
            'user.id','user.is_active','user.username','user.display_name',
            'user_role.user_id','user_role.role','user_role.unit'],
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


def publish(output, raw, *, enabled=True):
    """Seed the initial reference once; later agents may adapt it without being overwritten."""
    output=Path(output)
    if (output/'.arc/auth_contract.json').is_file():
        return []
    if not enabled:
        save_json(output/'.arc/auth_contract.json', {
            'enabled': False, 'predefined_login': False, 'protected_api': {'enabled': False},
        })
        return ['.arc/auth_contract.json']
    if not installed(output):
        return []
    target=output / BOOTSTRAP
    try:
        previous=json.loads(target.read_text().partition(' = ')[2].strip().removesuffix(';'))
    except (ValueError, IndexError):
        previous=[]
    old={item['username']:item for item in previous}
    accounts={}
    unresolved=[]
    conflicts=set()
    for row in source_data_records(raw, root_only=True):
        if row.get('lifecycle') != 'SEED':
            continue
        properties=row.get('properties',{})
        if row.get('entity') != 'test account' and not ('username' in properties and 'password' in properties):
            continue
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
            current["source_refs"].append(row["id"])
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
            'passwordHash':hashed,'bindings':bindings if isinstance(bindings,list) else [bindings],
            'source_refs': [row["id"]]}
    value = base_contract()
    if not accounts and not unresolved and not (os.getenv("AUTH_BOOTSTRAP_USERNAME") and os.getenv("AUTH_BOOTSTRAP_PASSWORD")):
        local = output / LOCAL_CREDENTIALS
        local.parent.mkdir(parents=True, exist_ok=True)
        gitignore = local.parent / ".gitignore"
        if not gitignore.exists():
            gitignore.write_text("predefined-login.json\n", encoding="utf-8")
        elif "predefined-login.json" not in gitignore.read_text(encoding="utf-8").splitlines():
            with gitignore.open("a", encoding="utf-8") as stream:
                stream.write("\npredefined-login.json\n")
        try:
            fd = os.open(local, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            credentials = json.loads(local.read_text(encoding="utf-8"))
        else:
            credentials = {"username": "demo", "password": secrets.token_urlsafe(18)}
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(credentials, stream, indent=2)
        salt = secrets.token_bytes(16)
        digest = hashlib.scrypt(credentials["password"].encode(), salt=salt, n=16384, r=8, p=1, dklen=64)
        username = credentials["username"]
        accounts[username] = {"id": "auth_" + hashlib.sha256(username.encode()).hexdigest()[:24],
            "username": username, "displayName": username,
            "passwordHash": "$".join(("scrypt", salt.hex(), digest.hex())), "bindings": [], "source_refs": []}
        value["local_credentials_file"] = LOCAL_CREDENTIALS
    values=list(accounts.values())
    target.write_text(MANAGED_BOOTSTRAP + "\n"
        + 'export const bootstrapAccounts: readonly {id:string; username:string; displayName:string; passwordHash:string; bindings:unknown[]; source_refs:string[]}[] = '
        + json.dumps(values, ensure_ascii=False, indent=2) + ';\n', encoding="utf-8")
    value['accounts_requiring_interpretation']=unresolved
    value['bootstrap_accounts']=[{key:record[key] for key in ('id','username','displayName','bindings','source_refs')} for record in values]
    save_json(output/'.arc/auth_contract.json',value)
    return ['backend/src/auth/bootstrap.ts','.arc/auth_contract.json']


def schema_entities():
    return deepcopy(FIXED_AUTH_ENTITIES)
