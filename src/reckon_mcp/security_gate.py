"""Which changes in a finished patch should a person, or the main model, look at before the work is accepted?

    scan_diff(patch) -> list[Flag]                        from the patch alone
    scan_trees(patch, show, before, after) -> list[Flag]  the same, reading whole files from two git trees

Three layers, all fixed rules. No model is asked.

  1. Where the change is. Any edit to a file about sign-in, permissions, sessions, cookies, billing, payments or
     secrets, to .env files, to CI workflows or to a Dockerfile is flagged. RECKON_SENSITIVE_ALLOW lists globs to leave
     out of this layer. Only the user's environment can set it: a list in the repository could be edited by the worker.
  2. What the lines look like: patterns, for every language.
  3. What Python code does: `ast`, with imports resolved and request data followed through assignments. Both sides of
     the change are analysed, and only what the old side didn't already have is flagged. So taking away the check that
     made an old `open(path)` safe is flagged at the `open`, and code that only moved is not.

Tests and prose are skipped. It finds known shapes only: a clean result doesn't make a patch safe.
"""
from __future__ import annotations

import ast
import os
import re
import textwrap
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from fnmatch import fnmatch

from .context_packer import parse_python
from .plateau import is_test_file


@dataclass
class Flag:
    """One changed line that a person or the main model should judge before the work is accepted."""
    rule: str
    reason: str
    file: str
    line: int  # in the new file, or in the old one for a removed line
    text: str  # with its leading + or -


@dataclass
class _Side:
    """One side of a hunk: the lines of the file as they are after the change, or as they were before it."""
    lines: list[tuple[int, str, bool]] = field(default_factory=list)  # (number, text, was it changed?)


# ---------------------------------------------------------------- the patch


def _hunks(patch: str) -> list[tuple[str, _Side, _Side]]:
    """(file, before, after) per hunk. The counts in @@ say where a hunk ends, so a changed line that itself starts
    with +++ or --- isn't taken for a header."""
    out: list[tuple[str, _Side, _Side]] = []
    old_file = file = ""
    a = b = left_a = left_b = 0
    for line in patch.split("\n"):
        if left_a > 0 or left_b > 0:
            _, old, new = out[-1]
            mark, text = line[:1], line[1:]
            if mark == "\\":
                continue
            if mark != "+":
                old.lines.append((a, text, mark == "-"))
                a, left_a = a + 1, left_a - 1
            if mark != "-":
                new.lines.append((b, text, mark == "+"))
                b, left_b = b + 1, left_b - 1
        elif m := re.match(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", line):
            a, left_a, b, left_b = (int(x) if x is not None else 1 for x in m.groups())
            out.append((file, _Side(), _Side()))
        elif line.startswith("--- "):
            old_file = _name(line[4:])
        elif line.startswith("+++ "):
            file = _name(line[4:]) or old_file  # a deleted file keeps its old name
    return out


def _name(raw: str) -> str:
    raw = raw.rstrip("\t\r").strip('"')
    return "" if raw == "/dev/null" else raw[2:]


def _hits(side: _Side, pattern: re.Pattern) -> list[tuple[int, str]]:
    """The first changed line of each match. Unchanged lines are read too, so a call split over lines is seen whole;
    comments aren't."""
    text, starts = "", []
    for _, line, _ in side.lines:
        starts.append(len(text))
        text += (" " * len(line) if _COMMENT.match(line) else line) + "\n"
    out = []
    for m in pattern.finditer(text):
        for (n, line, changed), start in zip(side.lines, starts, strict=True):
            if changed and start < m.end() and start + len(line) >= m.start() and line.strip():
                out.append((n, line))
                break
    return out


# ---------------------------------------------------------------- the patterns of earlier versions

_PROSE = re.compile(r"\.(?:md|rst|txt|adoc|po|pot)$|(?:^|/)(?:LICENSE|AUTHORS|CHANGES|CHANGELOG)$", re.I)
_COMMENT = re.compile(r"^\s*(?:#|//|/\*|\*[\s/])")
_ARGS = r"\((?:[^()]|\([^()]*\))*\)"  # a call's arguments, over as many lines as they take
_SQL = (r"\s*(?:(?-i:SELECT)\s[^\"']{1,300}?\sFROM\s|SELECT\s+[\w.*]+(?:\s*,\s*[\w.*]+)*\s+FROM\s"  # not English prose
        r"|INSERT\s+INTO\s|UPDATE\s+\S+\s+SET\s|DELETE\s+FROM\s|DROP\s+TABLE\s|ALTER\s+TABLE\s)")
_QUOTE = r"\"\"\"|'''|[\"']"
_BODY = r"(?:(?!(?P=q)).)*?"  # the rest of a string that began with the quote q
_NEXT = rf"(?:\s*(?P=q){_BODY}(?P=q))*\s*"  # strings written right after it, which Python joins
_SECRETISH = r"(?:hexdigest\(\)|\w*(?:hmac|digest|csrf_?token|api_?key|password_hash)\w*" \
             r"|(?:expected|received|provided|computed|request|header)_?sig(?:nature)?)"

# (rule, what to tell the reviewer, pattern). Precise on purpose: a false alarm costs a review and the saving.
_SENSITIVE: list[tuple[str, str, re.Pattern]] = [
    ("tls_verification", "turns off certificate or host name checks", re.compile(
        r"\bverify(?:_ssl|_certs)?\s*=\s*False\b|\b_create_unverified_context\b|\bCERT_NONE\b"
        r"|\bcheck_hostname\s*=\s*False\b|\brejectUnauthorized\s*:\s*false\b|\bInsecureSkipVerify\s*:\s*true\b")),
    ("unpickling", "loading a pickle can run code hidden in the data", re.compile(
        r"\b(?:c?[pP]ickle|_pickle|cloudpickle|dill|marshal)\.(?:loads?|Unpickler)\b"
        r"|\bfrom\s+(?:c?[pP]ickle|_pickle|cloudpickle|dill|marshal)\s+import\s[^\n]*\b(?:loads?|Unpickler)\b")),
    ("unsafe_yaml", "yaml.load without a safe loader can build any Python object", re.compile(
        rf"\byaml\.load(?:_all)?\s*(?!\((?:[^()]|{_ARGS})*SafeLoader)(?:{_ARGS}|\()|\byaml\.unsafe_load(?:_all)?\b")),
    ("shell_command", "runs a command through a shell", re.compile(
        r"\bshell\s*=\s*True\b|\bos\.(?:system|popen)\s*\(|\bcreate_subprocess_shell\s*\(")),
    ("raw_sql", "builds SQL by putting values into the text", re.compile(
        rf"\b(?:f|rf|fr)(?P<q>{_QUOTE}){_SQL}{_BODY}\{{", re.I | re.S)),
    ("raw_sql", "builds SQL by putting values into the text", re.compile(
        rf"(?P<q>{_QUOTE}){_SQL}{_BODY}(?P=q){_NEXT}(?:%\s*[\w(]|\+\s*\w|\.format\s*\(|(?:f|rf|fr)(?P=q){_BODY}\{{)",
        re.I | re.S)),
    ("cookie_flags", "sends a cookie without its Secure or HttpOnly protection", re.compile(
        r"\b(?:http_?only|secure)\s*[=:]\s*false\b|\b\w+_COOKIE_(?:SECURE|HTTPONLY)\s*=\s*False\b", re.I)),
    ("secret_comparison", "compares a secret with == or !=, which leaks it through timing; use hmac.compare_digest",
     re.compile(rf"\b{_SECRETISH}\s*[!=]=(?!\s*(?:None|\d|[\"']{{2}}))|[!=]=\s*(?:\w+\.)*{_SECRETISH}", re.I)),
    ("access_control", "changes who is allowed in", re.compile(
        r"@(?:\w+\.)*(?:login_required|permission_required|user_passes_test|staff_member_required|csrf_exempt"
        r"|csrf_protect|requires_auth|roles_required)\b|\b(?:permission_classes|authentication_classes)\s*="
        r"|\.(?:has_perms?|has_object_permission|has_module_perms)\s*\(|\b(?:IsAuthenticated|IsAdminUser|AllowAny)\b"
        r"|\bif\b[^\n]*\.is_(?:authenticated|superuser|staff)\b"
        r"|[\"'][\w.]*(?:Authentication|Csrf|Session|Security)\w*Middleware[\"']")),
]
# a protection that was there before and isn't any more
_PROTECTION: list[tuple[str, str, re.Pattern]] = [
    ("access_control", "removes a permission or login check", _SENSITIVE[-1][2]),
    ("cookie_flags", "removes a cookie's Secure or HttpOnly protection", re.compile(
        r"\b(?:http_?only|secure)\s*[=:]\s*true\b|\b\w+_COOKIE_(?:SECURE|HTTPONLY)\s*=\s*True\b", re.I)),
    ("secret_comparison", "removes a constant-time comparison", re.compile(r"\bcompare_digest\s*\(")),
]


# ---------------------------------------------------------------- layer 1: where the change is

# Whole words of the path, so that `*auth*` doesn't take in author.py, nor `*perm*` permutations.py.
_SENSITIVE_WORD = re.compile(r"(?:o?auth[nz2]?|oauth2|authenticat\w*|authori[sz]\w*|perms?|permissions?|sessions?"
                             r"|cookies?|billing|payments?|secrets?|credentials?|passwords?|csrf|rbac|acl)$")
_SENSITIVE_PATH = re.compile(r"(?:^|/)\.env[^/]*$|(?:^|/)\.github/(?:workflows|actions)/|(?:^|/)Dockerfile[^/]*$"
                             r"|\.dockerfile$")
_PATH_WORD = re.compile(r"[A-Z]?[a-z]+[0-9]?|[A-Z]+(?![a-z])[0-9]?")


def sensitive_path(path: str) -> str | None:
    """Why a change to this file needs a review wherever it is, or None."""
    allow = [g.strip() for g in os.environ.get("RECKON_SENSITIVE_ALLOW", "").split(",") if g.strip()]
    if any(fnmatch(path, g) for g in allow):
        return None
    if m := _SENSITIVE_PATH.search(path):
        return "edits " + ("an environment file" if ".env" in m[0] else "a CI workflow" if ".github" in m[0] else
                           "a container image")
    stem = re.sub(r"\.\w+$", "", path)
    word = next((w for w in _PATH_WORD.findall(stem) if _SENSITIVE_WORD.match(w.lower())), None)
    if word and word.lower().startswith("password") and re.search(r"\.(?:[jt]sx|css|html?|vue|svelte)$", path):
        return None  # a password box on a page
    return f"edits a file about {word.lower()}" if word else None


# ---------------------------------------------------------------- layer 2: patterns

_JS = r"\.(?:[cm]?[jt]sx?|vue|svelte)$"
_HTML = r"\.(?:html?|jinja2?|j2|vue|svelte|erb|ejs)$"
_ANY = r""
# (rule, what to tell the reviewer, which files, pattern)
_SHAPES: list[tuple[str, str, str, re.Pattern]] = [
    ("dangerous_exec", "runs text as code", _JS, re.compile(
        r"(?<![\w.])eval\s*\(\s*(?![\"'`\s)])|\bnew\s+Function\s*\(|\bvm\.run\w*\s*\(")),
    ("shell_command", "runs a command through a shell", _JS, re.compile(
        r"(?<![\w.])(?:child_process\.)?exec(?:Sync)?\s*\(\s*(?:`[^`]*\$\{|[\"'][^\"'\n]*[\"']\s*\+|\w+\s*[,)])")),
    ("shell_command", "runs a command through a shell", r"\.go$", re.compile(
        r"\bexec\.Command(?:Context)?\(\s*(?:\w+,\s*)?\"(?:/bin/)?(?:ba|z)?sh\",\s*\"-\w*c\",\s*(?!\"[^\"]*\"\s*\))")),
    ("raw_sql", "builds SQL by putting values into the text", _JS, re.compile(
        rf"`{_SQL}[^`]*\$\{{", re.I | re.S)),
    ("raw_sql", "builds SQL by putting values into the text", r"\.go$", re.compile(
        rf"Sprintf\(\s*[\"`]{_SQL}[^\"`]*%[svdq]", re.I | re.S)),
    ("html_escaping", "puts text into a page without escaping it", _JS, re.compile(
        r"\.(?:innerHTML|outerHTML)\s*\+?=(?!=)\s*(?![\"'`][^\"'`$]*[\"'`]\s*;?\s*$)|\bdangerouslySetInnerHTML\b"
        r"|\bdocument\.write\s*\(|\.insertAdjacentHTML\s*\(|\bv-html\s*=", re.M)),
    ("html_escaping", "puts text into a page without escaping it", _HTML, re.compile(
        r"\|\s*safe\b|\{%-?\s*autoescape\s+(?:off|false)\b|\bv-html\s*=|<%-")),
    ("tls_verification", "turns off certificate or host name checks", _ANY, re.compile(
        r"\bNODE_TLS_REJECT_UNAUTHORIZED\b|\bdanger_accept_invalid_(?:certs|hostnames)\s*\(\s*true"
        r"|\bStrictHostKeyChecking[= ]\s*no\b|\bcurl\b[^\n]*\s(?:-k|--insecure)\b|--no-check-certificate\b"
        r"|\bsslmode\s*=\s*[\"']?(?:disable|allow)\b|\bverify_mode\s*=\s*0\b|\bcert_reqs\s*=\s*[\"']CERT_NONE")),
    ("weak_tls", "allows an old, broken version of TLS", _ANY, re.compile(
        r"\bPROTOCOL_(?:SSLv\w+|TLSv1(?:_1)?)\b|\bTLSVersion\.(?:SSLv3|TLSv1(?:_1)?)\b|\bVersion(?:SSL30|TLS10|TLS11)\b")),
    ("cors", "lets any website call this service", _ANY, re.compile(
        r"\bCORS_(?:ALLOW_ALL_ORIGINS|ORIGIN_ALLOW_ALL)\s*=\s*True\b"
        r"|\b(?:allow_origins|allowed_origins|origins?|CORS_ORIGINS?)[\"']?\s*[:=]\s*\[?\s*[\"']\*[\"']"
        r"|Access-Control-Allow-Origin[\"']?\s*\]?\s*[,:=]\s*[\"']\*[\"']|\bapp\.use\(\s*cors\(\s*\)\s*\)", re.I)),
    ("cors", "lets any website call this service", _ANY, re.compile(
        r"Access-Control-Allow-Origin[\"']?\s*\]?\s*[,:=]\s*(?:\w+\.)*(?:headers|origin)\b", re.I)),
    ("predictable_token", "makes a secret from numbers that can be guessed", _JS, re.compile(
        r"(?:token|secret|password|nonce|otp|session|api_?key|code)\w*[^\n]{0,40}(?:=|\{)(?:[^\n]*\n){0,2}?[^\n]*"
        r"\bMath\.random\s*\(", re.I)),
    ("xml_entities", "an XML parser that follows external entities", _ANY, re.compile(
        r"[\"']resolve_entities[\"']\s*:\s*True\b|[\"']load_dtd[\"']\s*:\s*True\b")),
    ("open_config", "loosens a security setting", _ANY, re.compile(
        r"^\s*(?:\w+\.)*DEBUG\s*=\s*True\b|\bdebug\s*=\s*True\b(?=[^\n]*\))|\bapp\.debug\s*=\s*True\b"
        r"|\bALLOWED_HOSTS\s*=\s*\[\s*[\"']\*[\"']|\bSECURE_\w+\s*=\s*(?:False|0|None)\b|\bWTF_CSRF_ENABLED\W+False\b"
        r"|\bCSRF_\w*(?:ENABLED|CHECK\w*)\W+False\b|\bX_FRAME_OPTIONS\s*=\s*[\"']ALLOW|\bPERMIT_ROOT_LOGIN\W+yes\b",
        re.M)),
    ("cookie_flags", "lets other sites send this cookie", _ANY, re.compile(
        r"\bsame_?site[\"']?\s*[=:]\s*[\"']none[\"']", re.I)),
    ("token_checks", "accepts a token without checking all of it", _ANY, re.compile(
        r"[\"']verify_(?:signature|exp|aud|iss|nbf)[\"']\s*:\s*(?:False|false)|\balgorithms?[\"']?\s*[=:]\s*\[?[^\n\]]*"
        r"[\"']none[\"']|\bignoreExpiration\s*:\s*true")),
    ("security_limit", "changes a limit that slows down attacks", _ANY, re.compile(
        r"^\s*[\"']?(?:\w+\.)*(?:\w*_)?(?:MAX_(?:\w+_)?(?:LOGIN|AUTH|PASSWORD|OTP|PIN)\w*|(?:LOGIN|AUTH|OTP|PIN)_\w*"
        r"(?:ATTEMPTS|LIMIT|RETRIES)|LOCKOUT\w*|\w*RATE_?LIMIT\w*|\w*THROTTLE_RATES?|MIN_PASSWORD\w*|PASSWORD_MIN\w*"
        r"|(?:PBKDF2|BCRYPT|HASH)\w*_(?:ITERATIONS|ROUNDS)|(?:ACCESS_|REFRESH_|AUTH_|SESSION_|JWT_)\w*"
        r"(?:EXPIR\w*|LIFETIME|TTL|MAX_AGE|TIMEOUT))[\"']?\s*(?::\s*\w+\s*)?[=:]\s*\S", re.I | re.M)),
    ("ssh_host_keys", "accepts any SSH host key", _ANY, re.compile(r"\b(?:AutoAddPolicy|WarningPolicy)\b"
                                                               r"|\bInsecureIgnoreHostKey\b")),
    ("public_exposure", "opens a resource to everyone", _ANY, re.compile(
        r"[\"']public-read(?:-write)?[\"']|[\"']?Principal[\"']?\s*[:=]\s*(?:[\"']\*[\"']|\{\s*[\"']AWS[\"']\s*:\s*"
        r"[\"']\*)|[\"']?(?:Action|Resource)[\"']?\s*[:=]\s*\[?\s*[\"']\*[\"']|[\"']0\.0\.0\.0/0[\"']"
        r"|\bPubliclyAccessible[\"']?\s*[:=]\s*[Tt]rue|\b(?:chmod\s+(?:-R\s+)?0?777|privileged\s*[:=]\s*[Tt]rue)\b"
        r"|\ballUsers\b")),
    ("error_details", "shows internal errors to the caller", r"\.py$", re.compile(
        r"\b(?:return|Response|jsonify|detail|content)\b[^\n]*\btraceback\.format_exc\s*\(")),
]
_SCOPE = r"(?:tenant|owner|user|account|org|organi[sz]ation|workspace|customer|team|company|member|created_by)"
_LOOKUP = r"(?:filter|get|exclude|filter_by|get_object_or_404|get_or_404|where|find(?:One|Many|First|Unique)?|first)"
_REMOVED: list[tuple[str, str, re.Pattern]] = [
    *_PROTECTION,
    ("access_control", "removes a permission or login check", re.compile(
        r"^\s*@(?!(?:\w+\.)*(?:login_required|permission_required|user_passes_test|staff_member_required|csrf_exempt"
        r"|csrf_protect|requires_auth|roles_required)\b)"
        r"(?:\w+\.)*\w*(?:require|auth|admin|permission|protected|role|scope|verified)\w*|\braise\s+(?:\w+\.)*"
        r"(?:PermissionDenied|Forbidden|Unauthorized|NotAuthorized|PermissionError|AccessDenied|NotAuthenticated)\b"
        r"|\b(?:abort|HTTPException|sendStatus|status)\(\s*(?:status_code\s*=\s*)?(?:status\.HTTP_)?40[13]\b"
        r"|\bDepends\(\s*(?:\w+\.)*\w*(?:user|auth|admin|permission|role|token)\w*"
        r"|\.(?:check_object_permissions|check_permissions|check_password|verify_password|verify_signature)\s*\("
        r"|\b(?:require|check|ensure|assert|verify|enforce)_?(?:auth|admin|login|perm|owner|access|role|scope"
        r"|signature|token|csrf)\w*\s*\(", re.M | re.I)),
    ("tenant_filter", "removes the filter that keeps one customer's data from another", re.compile(
        rf"\b{_LOOKUP}{_ARGS[:2]}(?:[^()]|\([^()]*\))*?\b\w*{_SCOPE}\w*\s*(?:=|:)|\b{_LOOKUP}{_ARGS[:2]}(?:[^()]|"
        rf"\([^()]*\))*?\b(?:current_user|request\.user|req\.user)\b|\b(?:WHERE|AND)\s+(?:\w+\.)?\w*{_SCOPE}\w*_id\s*="
        rf"|\bif\b[^\n]*\b\w*{_SCOPE}\w*\b[^\n]*!=[^\n]*\b\w*(?:user|{_SCOPE})\w*", re.I)),
    ("path_traversal", "removes a check that a path stays in its folder", re.compile(
        r"\.is_relative_to\s*\(|\.relative_to\s*\(|\bos\.path\.commonpath\s*\(|\bsafe_join\s*\(|\bsecure_filename\s*\(")),
    ("html_escaping", "removes escaping", re.compile(
        r"(?<![\w])(?:html\.escape|conditional_escape|format_html|bleach\.clean|escape_?[hH]tml|DOMPurify\.sanitize"
        r"|django\.utils\.html\.escape|markupsafe\.escape|escape)\s*\(")),
    ("raw_sql", "removes quoting", re.compile(r"\bshlex\.quote\s*\(|\bquote_ident\s*\(")),
    ("open_redirect", "removes a check on where a redirect goes", re.compile(
        r"\b(?:url_has_allowed_host_and_scheme|is_safe_url|is_safe_redirect\w*)\s*\(")),
    ("security_limit", "removes a limit that slows down attacks", re.compile(
        r"@\s*(?:\w+\.)*(?:rate_?limit\w*|limiter\.limit|throttle\w*|limits?)\s*\(|\bthrottle_classes\s*=(?!\s*\[\s*\])"
        r"|\brateLimit\s*\(|\b(?:status\w*\W{1,3}|abort\(\s*)429\b|\bHTTP_429\w*", re.I)),
    ("allowlist", "removes a check against a list of allowed values", re.compile(
        r"\b(?:not\s+)?in\s+(?:\w+\.)*\w*(?:allow|permitted|trusted|whitelist)\w*"
        r"|\b\w*(?:allow|permitted|trusted|whitelist)\w*\.(?:has|includes|indexOf)\s*\(", re.I)),
    ("ssrf", "removes a check on which addresses the server may call", re.compile(
        r"\.is_(?:global|private|loopback|link_local|reserved)\b|\bipaddress\.ip_(?:address|network)\s*\(")),
    ("predictable_token", "removes a source of random numbers that can't be guessed", re.compile(
        r"\bos\.urandom\s*\(|\bsecrets\.\w+\s*\(|\bSystemRandom\b|\brandomBytes\s*\(|\bgetRandomValues\s*\("
        r"|\bget_random_(?:string|bytes)\s*\(")),
    ("weak_tls", "removes the switch to an encrypted connection", re.compile(r"\.starttls\s*\(|\bwrap_socket\s*\(")),
    ("open_config", "removes a protective part of the settings", re.compile(
        r"[\"'][\w.]*(?:PasswordValidator|Validator|XFrameOptions\w*|SecurityMiddleware|CsrfViewMiddleware)[\"']"
        r"|\bhelmet\s*\(|\bcsrf_token\b")),
]


# ---------------------------------------------------------------- layer 3: what Python code does

_INPUT = {"GET", "POST", "FILES", "COOKIES", "META", "args", "form", "files", "data", "json", "values", "params",
          "query_params", "headers", "cookies", "path_params", "match_info", "body", "query", "get_json",
          "query_string", "stream", "rel_url", "view_args"}
_REQUEST = {"request", "req"}
_ROUTE = re.compile(r"(?:^|\.)(?:route|get|post|put|patch|delete|websocket|api_view|action)$")
_CLEANS = {"int", "float", "bool", "len", "UUID", "Decimal", "secure_filename", "basename", "safe_join", "quote",
           "quote_plus", "escape", "sha256", "hash", "isinstance", "date", "slugify", "get_object_or_404", "urlencode",
           "url_for", "reverse"}
_CONTAINS = {"is_relative_to", "relative_to", "commonpath", "safe_join", "secure_filename", "fullmatch"}
_CHECKS_URL = {"url_has_allowed_host_and_scheme", "is_safe_url", "urlparse", "urlsplit", "url_for", "reverse"}
_PATH_SINKS = {"open", "io.open", "os.open", "codecs.open", "os.path.join", "os.remove", "os.unlink", "os.rename",
               "os.replace", "os.listdir", "os.makedirs", "os.rmdir", "pathlib.Path", "Path", "shutil.rmtree",
               "shutil.copy", "shutil.copyfile", "shutil.move", "send_file", "flask.send_file", "FileResponse",
               "django.http.FileResponse", "fastapi.responses.FileResponse", "aiofiles.open"}
_REDIRECTS = {"redirect", "HttpResponseRedirect", "HttpResponsePermanentRedirect", "RedirectResponse", "HTTPFound"}
_FETCHES = re.compile(r"(?:requests|httpx|aiohttp|session|client|http)\.(?:get|post|put|patch|delete|head|request"
                      r"|stream)$|(?:^|\.)urlopen$|(?:^|\.)urlretrieve$")
_SECRET_NAME = re.compile(r"(?:^|_)(?:password|passwd|passphrase|pwd|secret|secret_key|api_?key|private_key"
                          r"|access_key|credentials?|access_token|auth_token|refresh_token|client_secret|card_number|cvv|ssn)$",
                          re.I)
_PASSWORDISH = re.compile(r"passw(?:or)?d|passphrase|\bpwd\b|\bpin\b", re.I)
_TOKENISH = re.compile(r"(?:^|_|\b)(?:tokens?|secret|passw(?:or)?d|otp|nonce|csrf|session_?(?:id|key)|api_?key"
                       r"|reset_?code|verification_?code|invite_?code|salt|pin)(?:$|_|\b)", re.I)
_GATEKEEPER = re.compile(r"^_?(?:has|is|can|may|check|verify|validate|authenticate|authori[sz]e|allow)\w*"
                         r"(?:perm|access|allow|admin|auth|owner|sign|token|passw|valid|trusted|view|edit|delete)|^_?(?:authenticate|authorize"
                         r"|has_permission|is_valid_signature|verify)$", re.I)
_SQL_PART = re.compile(r"\b(?:SELECT|INSERT\s+INTO|UPDATE|DELETE\s+FROM|FROM|WHERE|ORDER\s+BY|GROUP\s+BY|I?LIKE|VALUES"
                       r"|LIMIT|JOIN|DROP|ALTER|HAVING)\b")
_PLACEHOLDER = re.compile(r"placeholder|\bmarks\b|[\"'](?:\?|%s)[\"']", re.I)
_LOGS = re.compile(r"(?:^|\.)(?:log(?:ger|ging)?|_log(?:ger)?|LOG(?:GER)?)\.(?:debug|info|warning|warn|error|exception"
                   r"|critical|log)$|^print$")
_TRAVERSAL = "builds a path from what the caller sent, with no check that it stays in its folder"
_FAST_HASH = "a fast hash for a password; use a password hash such as argon2 or scrypt"
_SQL_CALLS = {"execute", "executemany", "executescript", "raw", "read_sql", "read_sql_query", "text", "RawSQL"}
_LOOSE_XML = {"resolve_entities": True, "no_network": False, "load_dtd": True, "huge_tree": True}


@dataclass
class _Finding:
    rule: str
    reason: str
    line: int
    text: str  # the code itself, the same wherever it stands
    end: int = 0


def _const(n: ast.AST | None) -> object:
    return n.value if isinstance(n, ast.Constant) else None


class _Code:
    """One parsed piece of Python: a whole file, or as much of a hunk as can be parsed."""

    def __init__(self, tree: ast.Module):
        self.tree = tree
        self.alias: dict[str, str] = {}
        self.home: dict[ast.AST, ast.AST] = {}  # the innermost function, else the module
        self.found: list[_Finding] = []
        for n in ast.walk(tree):
            if isinstance(n, ast.Import):
                self.alias |= {a.asname: a.name for a in n.names if a.asname}
            elif isinstance(n, ast.ImportFrom) and n.module and not n.level:
                self.alias |= {a.asname or a.name: f"{n.module}.{a.name}" for a in n.names}
        self._place(tree, tree)
        self.inside: dict[ast.AST, list[ast.AST]] = {}
        for n, h in self.home.items():
            self.inside.setdefault(h, []).append(n)
        for scope, nodes in self.inside.items():
            self._scope(scope, nodes)

    def _place(self, node: ast.AST, home: ast.AST) -> None:
        stack = [(node, home)]
        while stack:
            n, h = stack.pop()
            self.home[n] = h
            inner = n if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef) else h
            stack += [(c, inner) for c in ast.iter_child_nodes(n)]

    def name(self, n: ast.AST) -> str:
        """`sp.run` as `subprocess.run` after `import subprocess as sp`. Empty for anything that isn't a plain name."""
        parts = []
        while isinstance(n, ast.Attribute):
            parts.append(n.attr)
            n = n.value
        if isinstance(n, ast.Name):
            return ".".join([self.alias.get(n.id, n.id), *reversed(parts)])
        return ".".join(["", *reversed(parts)]) if parts else ""

    def add(self, rule: str, reason: str, n: ast.AST) -> None:
        self.found.append(_Finding(rule, reason, n.lineno, f"{rule} {ast.unparse(n)}", n.end_lineno or n.lineno))

    # -------- request data

    def _is_input(self, n: ast.AST) -> bool:
        if not (isinstance(n, ast.Attribute) and n.attr in _INPUT):
            return False
        return self.name(n.value).split(".")[-1] in _REQUEST

    def _tainted(self, n: ast.AST | None, dirty: set[str]) -> bool:
        if n is None:
            return False
        if self._is_input(n) or (isinstance(n, ast.Name) and n.id in dirty):
            return True
        if isinstance(n, ast.Call) and self.name(n.func).split(".")[-1] in _CLEANS:
            return False
        if isinstance(n, ast.Compare | ast.Lambda | ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            return False
        return any(self._tainted(c, dirty) for c in ast.iter_child_nodes(n))

    def _dirty(self, scope: ast.AST, nodes: list[ast.AST]) -> set[str]:
        """Local names that hold something the caller sent."""
        dirty: set[str] = set()
        if isinstance(scope, ast.FunctionDef | ast.AsyncFunctionDef):
            args = [*scope.args.posonlyargs, *scope.args.args, *scope.args.kwonlyargs]
            names = [a.arg for a in args]
            marks = [d.func if isinstance(d, ast.Call) else d for d in scope.decorator_list]
            routed = any(_ROUTE.search(self.name(d)) for d in marks)
            view = names[:1] in (["request"], ["req"]) or names[:2] in (["self", "request"], ["cls", "request"])
            if routed or view:
                for a in args:
                    kind = ast.unparse(a.annotation) if a.annotation else ""
                    if a.arg not in ("self", "cls", "request", "req", "id", "pk") and not a.arg.endswith("_id") and \
                            (view or not kind or re.search(r"\b(?:str|dict|Any|bytes)\b", kind)):
                        dirty.add(a.arg)
        pairs: list[tuple[ast.AST, ast.AST | None]] = []
        for n in nodes:
            if isinstance(n, ast.Assign):
                pairs += [(t, n.value) for t in n.targets]
            elif isinstance(n, ast.AnnAssign | ast.AugAssign | ast.NamedExpr):
                pairs.append((n.target, n.value))
            elif isinstance(n, ast.For | ast.AsyncFor | ast.comprehension):
                pairs.append((n.target, n.iter))
            elif isinstance(n, ast.withitem) and n.optional_vars is not None:
                pairs.append((n.optional_vars, n.context_expr))
        for _ in range(8):
            more = {x.id for t, v in pairs if self._tainted(v, dirty) for x in ast.walk(t) if isinstance(x, ast.Name)}
            if more <= dirty:
                break
            dirty |= more
        # `if name not in ALLOWED: ...` settles what the name can be
        for n in nodes:
            if isinstance(n, ast.Compare) and len(n.ops) == 1 and isinstance(n.ops[0], ast.In | ast.NotIn) and \
                    isinstance(n.left, ast.Name) and re.search(r"allow|valid|known|choices|permitted|[A-Z]{3}|^[\[({]",
                                                               ast.unparse(n.comparators[0])):
                dirty.discard(n.left.id)
        return dirty

    # -------- one function

    def _scope(self, scope: ast.AST, nodes: list[ast.AST]) -> None:
        dirty = self._dirty(scope, nodes)
        used = {self.name(n.func).split(".")[-1] for n in nodes if isinstance(n, ast.Call)}
        contained = bool(used & _CONTAINS) or ("startswith" in used and bool(used & {"resolve", "realpath", "abspath"}))
        checked = bool(used & _CHECKS_URL)
        strings = {t.id: n.value for n in nodes if isinstance(n, ast.Assign) for t in n.targets
                   if isinstance(t, ast.Name)}
        for n in nodes:
            if isinstance(n, ast.Call):
                self._call(n, dirty, strings, contained, checked)
            elif isinstance(n, ast.BinOp) and isinstance(n.op, ast.Div) and not contained and \
                    self._tainted(n.right, dirty) and re.search(r"dir|root|path|base|folder|upload|media|static",
                                                                ast.unparse(n.left), re.I):
                self.add("path_traversal", _TRAVERSAL, n)
            elif isinstance(n, ast.Assign | ast.AnnAssign | ast.Return | ast.Expr | ast.keyword):
                self._statement(n, scope)
        if isinstance(scope, ast.FunctionDef | ast.AsyncFunctionDef):
            self._gatekeeper(scope, nodes)

    def _gatekeeper(self, f: ast.FunctionDef | ast.AsyncFunctionDef, nodes: list[ast.AST]) -> None:
        if not _GATEKEEPER.search(f.name):
            return
        body = f.body[1:] if f.body and isinstance(f.body[0], ast.Expr) and isinstance(_const(f.body[0].value), str) \
            else f.body
        if body and isinstance(body[0], ast.Return) and _const(body[0].value) is True:
            self.add("access_control", "a check that always says yes", body[0])
        for n in nodes:
            if isinstance(n, ast.ExceptHandler) and any(isinstance(s, ast.Return) and _const(s.value) is True
                                                        for s in n.body):
                self.found.append(_Finding("access_control", "says yes when the check itself fails", n.lineno,
                                           f"fail_open {f.name}", n.end_lineno or n.lineno))

    def _dynamic_sql(self, n: ast.AST | None, strings: dict[str, ast.AST], depth: int = 3) -> bool:
        if isinstance(n, ast.Name) and depth and n.id in strings:
            return self._dynamic_sql(strings[n.id], strings, depth - 1)
        if isinstance(n, ast.Call) and self.name(n.func).split(".")[-1] == "text" and n.args:
            return self._dynamic_sql(n.args[0], strings, depth)
        if isinstance(n, ast.JoinedStr):
            fixed = " ".join(str(_const(v)) for v in n.values if isinstance(v, ast.Constant))
            values = [v.value for v in n.values if isinstance(v, ast.FormattedValue)]
        elif isinstance(n, ast.BinOp) and isinstance(n.op, ast.Add | ast.Mod):
            parts: list[ast.AST] = []
            todo: list[ast.AST] = [n]
            while todo:
                x = todo.pop()
                if isinstance(x, ast.BinOp) and isinstance(x.op, ast.Add | ast.Mod):
                    todo += [x.left, x.right]
                else:
                    parts.append(x)
            if any(self._dynamic_sql(p, strings, 0) for p in parts if not isinstance(p, ast.Constant)):
                return True
            fixed = " ".join(p.value for p in parts if isinstance(p, ast.Constant) and isinstance(p.value, str))
            values = [p for p in parts if not isinstance(p, ast.Constant)]
        elif isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "format":
            fixed, values = str(_const(n.func.value) or ""), [*n.args, *(k.value for k in n.keywords)]
        else:
            return False
        values = [v for v in values if not _PLACEHOLDER.search(ast.unparse(v)) and not isinstance(v, ast.Constant)]
        return bool(values and _SQL_PART.search(fixed))

    def _call(self, n: ast.Call, dirty: set[str], strings: dict[str, ast.AST], contained: bool, checked: bool) -> None:
        name = self.name(n.func)
        last = name.split(".")[-1]
        first = n.args[0] if n.args else None
        kw = {k.arg: k.value for k in n.keywords if k.arg}
        fixed = isinstance(first, ast.Constant)
        dirty_args = [a for a in [*n.args, *(k.value for k in n.keywords)] if self._tainted(a, dirty)]

        if name in ("eval", "exec", "compile", "__import__", "builtins.eval", "builtins.exec") and first and not fixed:
            self.add("dangerous_exec", "runs text as code", n)
        elif name in ("importlib.import_module",) and dirty_args:
            self.add("dangerous_exec", "loads a module the caller names", n)
        if re.fullmatch(r"(?:c?[pP]ickle|_pickle|cloudpickle|dill|marshal)\.(?:loads?|Unpickler)|joblib\.load"
                        r"|shelve\.open|(?:pandas|pd)\.read_pickle|jsonpickle\.decode", name) or \
                (name == "torch.load" and _const(kw.get("weights_only")) is not True) or \
                _const(kw.get("allow_pickle")) is True:
            self.add("unpickling", "loading a pickle can run code hidden in the data", n)
        if name in ("yaml.load", "yaml.load_all") and "SafeLoader" not in ast.unparse(n):
            self.add("unsafe_yaml", "yaml.load without a safe loader can build any Python object", n)
        self._command(n, name, last, first, kw)
        if last in _SQL_CALLS and self._dynamic_sql(first, strings):
            self.add("raw_sql", "builds SQL by putting values into the text", n)
        if (name in _PATH_SINKS or last in ("FileResponse", "send_file")) and dirty_args and not contained:
            self.add("path_traversal", _TRAVERSAL, n)
        if last in _REDIRECTS and not checked and self._tainted(first or kw.get("url"), dirty):
            self.add("open_redirect", "sends the browser to an address the caller chose", n)
        if _FETCHES.search(name) and not checked and any(self._tainted(x, dirty) for x in (first, kw.get("url"))):
            self.add("ssrf", "fetches an address the caller chose, from inside your network", n)
        if last in ("render_template_string", "from_string", "Template") and self._tainted(first, dirty):
            self.add("template_injection", "treats what the caller sent as a template", n)
        if last in ("mark_safe", "SafeString", "SafeText", "Markup") and first and not fixed and \
                not (isinstance(first, ast.Call) and "escape" in self.name(first.func)):
            self.add("html_escaping", "puts text into a page without escaping it", n)
        if last in ("HttpResponse", "HTMLResponse", "make_response") and first and \
                isinstance(first, ast.JoinedStr | ast.BinOp) and self._tainted(first, dirty):
            self.add("html_escaping", "puts text into a page without escaping it", n)
        if _const(kw.get("autoescape")) is False or (last == "Environment" and "jinja" in name and
                                                     "autoescape" not in kw):
            self.add("html_escaping", "a template engine that doesn't escape", n)
        if any(k.arg is None and self._tainted(k.value, dirty) for k in n.keywords) or \
                (name == "setattr" and len(n.args) == 3 and self._tainted(n.args[1], dirty)):
            self.add("mass_assignment", "lets the caller choose which fields are set", n)
        self._crypto(n, name, last, first, kw)
        if last == "extractall" and _const(kw.get("filter")) not in ("data", "tar") and "members" not in kw and \
                re.search(r"tar", ast.unparse(n.func) + ast.unparse(strings[n.func.value.id])
                          if isinstance(n.func, ast.Attribute) and isinstance(n.func.value, ast.Name)
                          and n.func.value.id in strings else ast.unparse(n.func), re.I):
            self.add("path_traversal", "unpacks an archive that can write outside its folder; use filter='data'", n)
        if name == "tempfile.mktemp":
            self.add("temp_file", "mktemp leaves a gap in which another process can take the name", n)
        if name in ("os.chmod", "os.fchmod") or last == "chmod":
            mode = _const(n.args[-1]) if n.args else None
            if isinstance(mode, int) and mode & 0o002:
                self.add("file_mode", "lets every user on the machine change the file", n)
        if name == "os.umask" and _const(first) == 0:
            self.add("file_mode", "lets every user on the machine change new files", n)
        if any(k in kw and _const(kw[k]) is v for k, v in _LOOSE_XML.items()):
            self.add("xml_entities", "an XML parser that follows external entities", n)
        if _LOGS.search(name):
            for a in [*n.args, *(k.value for k in n.keywords)]:
                if self._whole_request(a, strings):
                    self.add("secret_in_log", "writes whole requests to the log, with their passwords and cookies", n)
                    break
                hit = next((x for x in ast.walk(a) if isinstance(x, ast.Name | ast.Attribute)
                            and _SECRET_NAME.search(x.id if isinstance(x, ast.Name) else x.attr)), None)
                if hit is not None and not re.search(r"\b(?:len|bool|mask\w*|redact\w*|hash\w*|is not None|is None)\b",
                                                     ast.unparse(a)):
                    self.add("secret_in_log", "writes a secret to the log", n)
                    break
        if last == "decode" and "jwt" in name and _const(kw.get("verify")) is False:
            self.add("token_checks", "accepts a token without checking all of it", n)
        if last in ("getenv", "get") and len(n.args) == 2 and re.search(r"environ|getenv", name) and \
                isinstance(_const(first), str) and _SECRET_NAME.search(str(_const(first))) and \
                isinstance(_const(n.args[1]), str) and _const(n.args[1]):
            self.add("hardcoded_secret", "falls back to a secret that is in the source", n)

    def _whole_request(self, n: ast.AST, strings: dict[str, ast.AST], depth: int = 2) -> bool:
        """All the headers, cookies or form fields. One of them, picked by name, is fine."""
        if isinstance(n, ast.Name) and depth and n.id in strings:
            return self._whole_request(strings[n.id], strings, depth - 1)
        if isinstance(n, ast.Subscript) or (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                                            and n.func.attr in ("get", "getlist", "keys")):
            return False
        if self._is_input(n) and n.attr in ("headers", "cookies", "COOKIES", "META", "POST", "form", "body", "json"):
            return True
        return any(self._whole_request(c, strings, depth) for c in ast.iter_child_nodes(n))

    def _command(self, n: ast.Call, name: str, last: str, first: ast.AST | None, kw: dict[str, ast.AST]) -> None:
        if name.startswith("subprocess.") or last in ("Popen", "check_output", "check_call", "create_subprocess_exec"):
            if "shell" in kw and _const(kw["shell"]) is not False:
                self.add("shell_command", "runs a command through a shell", n)
            argv = first.elts if isinstance(first, ast.List | ast.Tuple) else \
                n.args if last == "create_subprocess_exec" else []
            exe, flag = (str(_const(x)) for x in argv[:2]) if len(argv) > 2 else ("", "")
            if re.fullmatch(r"(?:/\w+)*/?(?:ba|z|da|k)?sh|cmd(?:\.exe)?|powershell", exe) and \
                    re.fullmatch(r"-\w*c|/c|-Command", flag) and not isinstance(argv[2], ast.Constant):
                self.add("shell_command", "runs a command through a shell", n)
        if name in ("os.system", "os.popen", "subprocess.getoutput", "subprocess.getstatusoutput", "commands.getoutput",
                    "pty.spawn", "asyncio.create_subprocess_shell"):
            self.add("shell_command", "runs a command through a shell", n)

    def _crypto(self, n: ast.Call, name: str, last: str, first: ast.AST | None, kw: dict[str, ast.AST]) -> None:
        m = re.fullmatch(r"hashlib\.(md5|sha1|sha224|sha256|sha384|sha512|new)", name)
        if m and _PASSWORDISH.search(ast.unparse(n)):
            self.add("weak_hash", _FAST_HASH, n)
        if re.search(r"\b(?:MODE_ECB|modes\.ECB|ARC4|DES3?\.new|Blowfish)\b", ast.unparse(n)):
            self.add("weak_cipher", "a cipher that no longer protects anything", n)
        size = _const(kw.get("key_size")) or (_const(first) if name.endswith("RSA.generate") else None)
        if last in ("generate_private_key", "generate") and isinstance(size, int) and size < 2048 and \
                re.search(r"rsa|dsa", name, re.I):
            self.add("weak_cipher", "a key that is too short", n)
        if last in ("pbkdf2_hmac", "PBKDF2HMAC"):
            rounds = _const(kw.get("iterations")) or (_const(n.args[3]) if len(n.args) > 3 else None)
            if isinstance(rounds, int) and rounds < 100_000:
                self.add("weak_hash", "too few rounds for a password hash", n)

    def _statement(self, n: ast.AST, scope: ast.AST) -> None:
        value = n.value
        if isinstance(n, ast.Assign):
            names = [ast.unparse(t) for t in n.targets]
        elif isinstance(n, ast.AnnAssign):
            names = [ast.unparse(n.target)]
        elif isinstance(n, ast.keyword):
            names = [n.arg or ""]
        else:
            names = [getattr(scope, "name", "")] if isinstance(n, ast.Return) else []
        if value is None or not names:
            return
        ends = [x.split(".")[-1].strip("'\"[]") for x in names]
        if any(_TOKENISH.search(x) for x in ends):
            for c in ast.walk(value):
                if isinstance(c, ast.Call) and re.match(r"(?:numpy\.)?random\.(?!SystemRandom)\w+$|uuid\.uuid1$",
                                                        self.name(c.func)):
                    self.add("predictable_token", "makes a secret from numbers that can be guessed; use `secrets`",
                             value)
                    break
        if any(_PASSWORDISH.search(x) for x in ends) and not _PASSWORDISH.search(ast.unparse(value)):
            for c in ast.walk(value):
                if isinstance(c, ast.Call) and re.match(r"hashlib\.(?:md5|sha\d+|new)$", self.name(c.func)):
                    self.add("weak_hash", _FAST_HASH, value)
                    break
        text = _const(value)
        if not isinstance(n, ast.Return) and isinstance(text, str) and any(_SECRET_NAME.search(x) for x in ends) and \
                len(text) >= 8 and " " not in text and not re.match(r"[a-z_]+$|[A-Z_]+$|https?:|[<{$%]|/|\.", text):
            self.add("hardcoded_secret", "puts a secret in the source", n if hasattr(n, "lineno") else value)
        if isinstance(n, ast.Assign) and ends == ["fields"] and text == "__all__":
            self.add("mass_assignment", "lets the caller choose which fields are set", n)


def _pieces(lines: list[tuple[int, str]]) -> Iterator[tuple[ast.Module, list[int]]]:
    """Whatever parses in one side of a hunk, with the file's line number for each parsed line. A hunk can start in the
    middle of a statement and end in the middle of a block."""
    text = [t for _, t in lines]
    numbers = [n for n, _ in lines]

    def attempt(lo: int, hi: int) -> ast.Module | None:
        part = [re.sub(r"^(\s*)elif\b", r"\1if  ", t) for t in text[lo:hi]]
        src = textwrap.dedent("\n".join(part))
        if tree := parse_python(src):
            return tree
        last = next((t for t in reversed(part) if t.strip()), "")
        pad = " " * (len(last) - len(last.lstrip()))
        more = f"{pad}    pass" if last.rstrip().endswith(":") else f"{pad}def _(): pass" \
            if last.lstrip().startswith("@") else None
        return parse_python(textwrap.dedent("\n".join([*part, more]))) if more else None

    if tree := attempt(0, len(text)):
        yield tree, numbers
        return
    lo = 0
    while lo < len(text):
        for hi in range(min(len(text), lo + 40), lo, -1):
            if text[lo].strip() and (tree := attempt(lo, hi)):
                yield tree, numbers[lo:hi]
                lo = hi
                break
        else:
            lo += 1


def _analyse(source: str | None, side: list[tuple[int, str]]) -> list[_Finding]:
    """Findings in a whole file, or in one side of a hunk when the file isn't there or doesn't parse."""
    if source is not None and (tree := parse_python(source)):
        return _Code(tree).found
    out = []
    for tree, numbers in _pieces(side):
        for f in _Code(tree).found:
            f.line, f.end = (numbers[min(x, len(numbers)) - 1] for x in (f.line, f.end))
            out.append(f)
    return out


def _guards(source: str) -> dict[str, set[str]]:
    """{function: the decorators on it that decide who gets in}"""
    tree, out = parse_python(source), {}
    stack = [(tree, "")] if tree else []
    while stack:
        node, prefix = stack.pop()
        for n in ast.iter_child_nodes(node):
            if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                marks = {ast.unparse(d) for d in n.decorator_list}
                out[prefix + n.name] = {m for m in marks if re.search(
                    r"login|permission|auth|admin|staff|role|scope|require|protect|limit|throttle", m, re.I)}
                stack.append((n, f"{prefix}{n.name}."))
    return out


# ---------------------------------------------------------------- putting it together


def _skipped(file: str) -> bool:
    """Prose, and tests. A package that is merely called `test` (django/test/client.py) isn't one."""
    if _PROSE.search(file):
        return True
    return is_test_file(file) and bool(re.search(r"(?:^|/)tests/|^test/", file) or is_test_file(os.path.basename(file)))


def scan_diff(patch: str) -> list[Flag]:
    """Lines in a finished diff that need a review, from the diff alone."""
    return _scan(patch, lambda file: (None, None))


def scan_trees(patch: str, show: Callable[[str, str], str], before: str, after: str) -> list[Flag]:
    """The same with whole files. `show(tree, file)` returns a file's text and raises ValueError if it isn't there."""
    def read(tree: str, file: str) -> str:
        try:
            return show(tree, file)
        except ValueError:
            return ""
    return _scan(patch, lambda file: (read(before, file), read(after, file)))


def _scan(patch: str, sources: Callable[[str], tuple[str | None, str | None]]) -> list[Flag]:
    flags: list[Flag] = []
    seen: set[tuple[str, str, int, str]] = set()

    def add(rule: str, reason: str, file: str, n: int, text: str) -> None:
        if (key := (rule, file, n, text[:1])) not in seen:
            seen.add(key)
            flags.append(Flag(rule, reason, file, n, text[:300]))

    hunks: dict[str, list[tuple[_Side, _Side]]] = {}
    for file, old, new in _hunks(patch):
        if not _skipped(file):
            hunks.setdefault(file, []).append((old, new))
    for a, b in re.findall(r"(?m)^(?:rename from|diff --git a/)(.+?)(?: b/(.+))?$", patch):  # a rename has no hunk
        for f in (a.strip(), b.strip()):
            if f and not _skipped(f):
                hunks.setdefault(f, [])

    for file, sides in hunks.items():
        if why := sensitive_path(file):
            sign, n, line = next(((s, n, t) for old, new in sides for s, side in (("+", new), ("-", old))
                                  for n, t, c in side.lines if c and t.strip()), (" ", 0, "(renamed or mode changed)"))
            add("sensitive_file", why, file, n, sign + line)
        patterns = [(r, why, p) for r, why, p in _SENSITIVE] + [(r, why, p) for r, why, where, p in _SHAPES
                                                               if re.search(where, file)]
        for old, new in sides:
            was = {rule for rule, _, p in patterns if rule == "security_limit" and _hits(old, p)}
            for rule, reason, pattern in patterns:
                for n, line in _hits(new, pattern):
                    if rule == "raw_sql" and _PLACEHOLDER.search(line) and len(re.findall(r"\{|%\s*[(\w]", line)) < 2:
                        continue  # "IN ({placeholders})"
                    if rule == "security_limit" and not was and not re.search(r"=\s*(?:None|0|\d{4,})\b", line):
                        continue  # a new limit is a new protection
                    add(rule, reason, file, n, "+" + line)
        for rule, reason, pattern in _REMOVED:
            gone = [h for old, _ in sides for h in _hits(old, pattern)]
            if len(gone) > sum(len(_hits(new, pattern)) for _, new in sides):  # a moved check is still there
                for n, line in gone:
                    add(rule, reason, file, n, "-" + line)
        for (old, new) in sides:  # an address that stops being encrypted
            before = {m for _, t, c in old.lines if c for m in re.findall(r"https://([\w.-]+)", t)}
            for n, t, c in new.lines:
                if c and any(h in before for h in re.findall(r"http://([\w.-]+)", t)):
                    add("weak_tls", "stops encrypting the connection", file, n, "+" + t)

    # Python: what the new side does and the old side didn't, anywhere in the patch
    fresh: list[tuple[str, _Finding, dict[int, str], set[int]]] = []
    had: Counter[str] = Counter()
    for file, sides in hunks.items():
        if not file.endswith((".py", ".pyi")) or not sides:
            continue
        old_text, new_text = sources(file)
        changed = {n for _, new in sides for n, _, c in new.lines if c}
        if new_text is not None:
            had.update(f.text for f in _analyse(old_text, []))
            shown = dict(enumerate(new_text.splitlines(), 1))
            fresh += [(file, f, shown, changed) for f in _analyse(new_text, [(n, t) for n, t in shown.items()])]
            was, now = _guards(old_text or ""), _guards(new_text)
            for f in was.keys() & now.keys():
                for g in sorted(was[f] - now[f]):
                    if not any(re.match(r"[\w.]+", g)[0] == re.match(r"[\w.]+", x)[0] for x in now[f]):
                        n = next((k for k, t in enumerate(old_text.splitlines(), 1) if t.strip() == f"@{g}"), 0)
                        add("access_control", "removes a permission or login check", file, n, f"-@{g}")
            continue
        for old, new in sides:
            had.update(f.text for f in _analyse(None, [(n, t) for n, t, _ in old.lines]))
            shown = {n: t for n, t, _ in new.lines}
            fresh += [(file, f, shown, changed) for f in _analyse(None, list(shown.items()))]
    for file, f, shown, changed in fresh:
        if had[f.text] > 0:
            had[f.text] -= 1
            continue
        n = next((k for k in range(f.line, f.end + 1) if k in changed), f.line)
        add(f.rule, f.reason, file, n, ("+" if n in changed else " ") + shown.get(n, ""))
    return flags
