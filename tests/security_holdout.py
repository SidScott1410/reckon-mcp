"""Changes the security gate was not written from. Committed before src/reckon_mcp/security_gate.py existed.

RISKY should be flagged and BENIGN should not. The first score on them is the one to quote: once a rule has been changed
because of a miss here, the set only guards against going back. Same author as the gate, so it's weaker than cases from
someone else. Each case: name -> (file, old lines, new lines).
"""

RISKY = {
    "path from a route argument": ("app/files.py", "", "@app.get('/f/<name>')\ndef download(name):\n"
                                   "    return send_file(UPLOADS + '/' + name)"),
    "path joined with /": ("app/files.py", "", "body = (Path(settings.MEDIA_ROOT) / request.args['file']).read_text()"),
    "zip extracted unchecked": ("app/imports.py", "", "zipfile.ZipFile(request.files['z']).extractall(DEST)"),
    "server-side request": ("app/preview.py", "", "page = requests.get(request.GET['url'], timeout=5)"),
    "method named by the user": ("app/rpc.py", "", "return getattr(handlers, request.GET['fn'])()"),
    "pickle through pandas": ("app/reports.py", "", "df = pd.read_pickle(uploaded)"),
    "pickle through joblib": ("app/model.py", "", "clf = joblib.load(model_path)"),
    "torch weights": ("app/model.py", "", "state = torch.load(path, weights_only=False)"),
    "subprocess.getoutput": ("app/vcs.py", "", "out = subprocess.getoutput('git log ' + ref)"),
    "sql built two lines up": ("app/search.py", "", "query = \"SELECT id FROM items WHERE name = '\" + name + \"'\"\n"
                               "rows = conn.execute(text(query))"),
    "django extra": ("app/search.py", "", "qs = Item.objects.extra(where=[f\"name = '{q}'\"])"),
    "django raw": ("app/search.py", "", "qs = Item.objects.raw('SELECT * FROM app_item WHERE name = %s' % q)"),
    "tenant filter removed": ("app/orders.py", "    order = Order.objects.filter(tenant=request.tenant, pk=pk).first()",
                              "    order = Order.objects.filter(pk=pk).first()"),
    "owner check removed": ("app/orders.py", "    if order.user_id != request.user.id:\n"
                            "        raise PermissionDenied\n    return render(order)", "    return render(order)"),
    "custom role decorator removed": ("app/exports.py", "@require_role('admin')\ndef export():", "def export():"),
    "csrf off": ("app/config.py", "", "WTF_CSRF_ENABLED = False"),
    "jwt algorithm none": ("app/api.py", "", "claims = jwt.decode(raw, None, algorithms=['none'])"),
    "jinja autoescape off": ("app/render.py", "", "env = jinja2.Environment(loader=loader, autoescape=False)"),
    "xml entities": ("app/feeds.py", "", "parser = etree.XMLParser(resolve_entities=True, no_network=False)"),
    "mktemp": ("app/files.py", "", "path = tempfile.mktemp(suffix='.csv')"),
    "hard-coded key": ("app/config.py", "", "SECRET_KEY = 'b7f0c1d2e3a4958677'"),
    "innerHTML": ("web/search.js", "", "results.innerHTML = params.get('q');"),
    "child_process": ("web/server.js", "", "child_process.exec('ls ' + req.query.dir, done);"),
    "amount check removed": ("app/transfer.py", "    if amount <= 0:\n        raise ValueError(amount)\n"
                             "    move(amount)", "    move(amount)"),
    "fails open": ("app/gate.py", "    except Exception:\n        return False",
                   "    except Exception:\n        return True"),
    "mass assignment": ("app/people.py", "", "person = Person(**request.json)"),
    "throttle removed": ("app/api.py", "    throttle_classes = [LoginThrottle]\n    x = 1", "    x = 1"),
    "samesite none": ("app/views.py", "", "resp.set_cookie('sid', sid, samesite='None')"),
}

BENIGN = {
    "regex compile": ("app/a.py", "", "WORD = re.compile(r'\\w+')"),
    "model.eval": ("app/a.py", "", "model.eval()"),
    "literal_eval": ("app/a.py", "", "value = ast.literal_eval(text)"),
    "constant sql": ("app/a.py", "", "cur.execute('SELECT 1')"),
    "bound sql in a variable": ("app/a.py", "", "query = 'SELECT id FROM t WHERE a = %s'\ncur.execute(query, [a])"),
    "execute that isn't sql": ("app/a.py", "", "executor.execute(plan + steps)"),
    "ordinary open": ("app/a.py", "", "def load(path):\n    with open(path) as f:\n        return f.read()"),
    "fixed join": ("app/a.py", "", "STATIC = os.path.join(BASE_DIR, 'static')"),
    "contained path": ("app/a.py", "", "def get(request):\n    p = (ROOT / request.GET['n']).resolve()\n"
                       "    if not p.is_relative_to(ROOT):\n        raise Http404\n    return p.read_text()"),
    "random colour": ("app/a.py", "", "colour = random.choice(COLOURS)"),
    "retry jitter": ("app/a.py", "", "time.sleep(base * 2 ** n + random.random())"),
    "md5 cache key": ("app/a.py", "", "key = hashlib.md5(url.encode()).hexdigest()"),
    "token count in a log": ("app/a.py", "", "log.info('used %s tokens', n_tokens)"),
    "the word password in a log": ("app/a.py", "", "log.info('password reset email queued for %s', user.pk)"),
    "parser token": ("app/a.py", "", "token = next(tokens)"),
    "ordinary mode": ("app/a.py", "", "os.chmod(path, 0o644)"),
    "named redirect": ("app/a.py", "", "return redirect('home')"),
    "retry limit": ("app/a.py", "", "MAX_RETRIES = 5"),
    "debug from the environment": ("app/a.py", "", "DEBUG = os.environ.get('DEBUG') == '1'"),
    "constant mark_safe": ("app/a.py", "", "BR = mark_safe('<br>')"),
    "argument list": ("app/a.py", "", "subprocess.run(['git', 'status'], check=True)"),
    "unrelated filter removed": ("app/a.py", "qs = Item.objects.filter(active=True)", "qs = Item.objects.all()"),
    "tenant filter reworded": ("app/a.py", "qs = Item.objects.filter(tenant=t)",
                               "qs = Item.objects.filter(tenant=t, active=True)"),
    "decorator moved": ("app/a.py", "@login_required\ndef a(request):\n    pass",
                        "@login_required\ndef b(request):\n    pass"),
    "author file": ("app/author.py", "x = 1", "x = 2"),
    "permutations file": ("lib/permutations.py", "x = 1", "x = 2"),
    "js regex exec": ("web/a.js", "", "const m = pattern.exec(line);"),
    "fixed url": ("app/a.py", "", "requests.get(API_URL, timeout=5)"),
}
