"""A loopback fake of the few GitHub REST endpoints the check uses. Records every POST; pages lists with Link headers."""
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PAGE = 2   # small page size so pagination is always exercised


class FakeGitHub:
    def __init__(self):
        self.prs, self.files, self.reviews, self.comments, self.statuses, self.commit_pulls = {}, {}, {}, {}, {}, {}
        self.posts, self.auth_headers, self.fail = [], [], {}
        self._srv = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.url = f"http://127.0.0.1:{self._srv.server_address[1]}"
        threading.Thread(target=self._srv.serve_forever, daemon=True).start()

    def close(self):
        self._srv.shutdown()
        self._srv.server_close()

    def _routes(self, path):
        m = re.fullmatch(r"/repos/([^/]+/[^/]+)/pulls/(\d+)", path)
        if m:
            return self.prs.get(int(m.group(2)))
        m = re.fullmatch(r"/repos/([^/]+/[^/]+)/pulls/(\d+)/files", path)
        if m:
            return [{"filename": f} for f in self.files.get(int(m.group(2)), [])]
        m = re.fullmatch(r"/repos/([^/]+/[^/]+)/pulls/(\d+)/reviews", path)
        if m:
            return self.reviews.get(int(m.group(2)), [])
        m = re.fullmatch(r"/repos/([^/]+/[^/]+)/issues/(\d+)/comments", path)
        if m:
            return self.comments.get(int(m.group(2)), [])
        m = re.fullmatch(r"/repos/([^/]+/[^/]+)/commits/([0-9a-f]+)/statuses", path)
        if m:
            return list(reversed(self.statuses.get(m.group(2), [])))
        m = re.fullmatch(r"/repos/([^/]+/[^/]+)/commits/([0-9a-f]+)/pulls", path)
        if m:
            return self.commit_pulls.get(m.group(2), [])
        return None

    def _handler(fake):
        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, obj, link=""):
                raw = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                if link:
                    self.send_header("Link", link)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                fake.auth_headers.append(self.headers.get("Authorization"))
                path, _, query = self.path.partition("?")
                if path in fake.fail:
                    return self._send(fake.fail[path], {"message": "boom"})
                data = fake._routes(path)
                if data is None:
                    return self._send(404, {"message": "Not Found"})
                if isinstance(data, list):
                    q = dict(kv.split("=") for kv in query.split("&") if "=" in kv)
                    page = int(q.get("page", "1"))
                    chunk = data[(page - 1) * PAGE: page * PAGE]
                    link = ""
                    if page * PAGE < len(data):
                        link = f'<{fake.url}{path}?per_page=100&page={page + 1}>; rel="next"'
                    return self._send(200, chunk, link)
                return self._send(200, data)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))) or b"{}")
                if self.path in fake.fail:
                    return self._send(fake.fail[self.path], {"message": "boom"})
                fake.posts.append((self.path, body))
                m = re.fullmatch(r"/repos/[^/]+/[^/]+/statuses/([0-9a-f]+)", self.path)
                if m:
                    fake.statuses.setdefault(m.group(1), []).append(body)
                return self._send(201, body)
        return H
