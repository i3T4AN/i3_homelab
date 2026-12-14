"""Session-owned interactive SSH terminals, carried over authenticated HTTP."""
import base64
import errno
import fcntl
import os
import pty
import secrets
import select
import signal
import struct
import subprocess
import termios
import threading
import time


def dimensions(cols, rows):
    if type(cols) is not int or type(rows) is not int or not 20 <= cols <= 500 or not 5 <= rows <= 200:
        raise ValueError('Invalid terminal dimensions.')
    return cols, rows


class TerminalSession:
    LIMIT = 512 * 1024

    def __init__(self, owner, device, command, cols, rows):
        self.id = secrets.token_urlsafe(24)
        self.owner, self.device = owner, device
        self.condition = threading.Condition()
        self.input_lock = threading.Lock()
        self.buffer = bytearray()
        self.start = 0
        self.last_seen = time.monotonic()
        self.closed = False
        self.exit_code = None
        master, slave = pty.openpty()
        self.fd = master
        try:
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack('HHHH', rows, cols, 0, 0))
            self.process = subprocess.Popen(command, stdin=slave, stdout=slave, stderr=slave,
                close_fds=True, start_new_session=True,
                env={**os.environ, 'TERM': 'xterm-256color', 'LANG': 'C.UTF-8'})
        except Exception:
            os.close(master)
            raise
        finally:
            os.close(slave)
        os.set_blocking(master, False)
        threading.Thread(target=self._reader, daemon=True).start()

    def _reader(self):
        try:
            while True:
                if self.closed:
                    break
                readable, _, _ = select.select([self.fd], [], [], 1)
                if self.closed:
                    break
                if not readable:
                    if self.process.poll() is not None:
                        break
                    continue
                try:
                    chunk = os.read(self.fd, 65536)
                except OSError as error:
                    if error.errno == errno.EAGAIN:
                        continue
                    break
                if not chunk:
                    break
                with self.condition:
                    self.buffer.extend(chunk)
                    excess = len(self.buffer) - self.LIMIT
                    if excess > 0:
                        del self.buffer[:excess]
                        self.start += excess
                    self.condition.notify_all()
        except (OSError, ValueError):
            pass
        finally:
            self.close()

    def read(self, cursor, wait=18):
        if type(cursor) is not int or cursor < 0:
            raise ValueError('Invalid terminal cursor.')
        with self.condition:
            self.last_seen = time.monotonic()
            if cursor > self.start + len(self.buffer):
                raise ValueError('Invalid terminal cursor.')
            deadline = time.monotonic() + wait
            while cursor == self.start + len(self.buffer) and not self.closed:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self.condition.wait(remaining)
            reset = cursor < self.start
            cursor = max(cursor, self.start)
            data = bytes(self.buffer[cursor-self.start:cursor-self.start+65536])
            return {'data': base64.b64encode(data).decode(), 'cursor': cursor+len(data),
                'reset': reset, 'closed': self.closed and cursor+len(data) >= self.start+len(self.buffer), 'exit_code': self.exit_code}

    def write(self, encoded):
        if not isinstance(encoded, str):
            raise ValueError('Invalid terminal input.')
        try:
            data = base64.b64decode(encoded, validate=True)
        except (ValueError, TypeError):
            raise ValueError('Invalid terminal input.') from None
        if not data or len(data) > 32768:
            raise ValueError('Send between 1 and 32768 bytes at a time.')
        with self.input_lock:
            if self.closed:
                raise ValueError('This terminal has disconnected.')
            self.last_seen = time.monotonic()
            deadline = time.monotonic() + 5
            view = memoryview(data)
            try:
                while view:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not select.select([], [self.fd], [], remaining)[1]:
                        raise ValueError('Terminal is busy. Try again.')
                    try:
                        view = view[os.write(self.fd, view):]
                    except BlockingIOError:
                        continue
            except OSError:
                raise ValueError('This terminal has disconnected.') from None

    def resize(self, cols, rows):
        dimensions(cols, rows)
        with self.input_lock:
            if self.closed:
                raise ValueError('This terminal has disconnected.')
            try:
                fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack('HHHH', rows, cols, 0, 0))
                os.killpg(self.process.pid, signal.SIGWINCH)
            except OSError:
                raise ValueError('This terminal has disconnected.') from None
            self.last_seen = time.monotonic()

    def close(self):
        with self.input_lock, self.condition:
            if self.closed:
                return
            self.closed = True
            try:
                if self.process.poll() is None:
                    os.killpg(self.process.pid, signal.SIGTERM)
                    try:
                        self.process.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        os.killpg(self.process.pid, signal.SIGKILL)
                        self.process.wait(timeout=2)
                self.exit_code = self.process.poll()
            except ProcessLookupError:
                self.exit_code = self.process.poll()
            finally:
                os.close(self.fd)
                self.condition.notify_all()


class TerminalManager:
    def __init__(self, config):
        self.config = config
        self.sessions = {}
        self.lock = threading.RLock()

    def target(self, ident):
        if not self.config.get('terminal_key'):
            raise ValueError('Terminal access is not configured.')
        device = next((d for d in self.config['devices'] if d['id'] == ident and d.get('ssh_user')), None)
        if device:
            return device, []
        containers = {'ct-'+str(n): n for n in self.config.get('terminal_containers', [])}
        if ident in containers:
            parent = next((d for d in self.config['devices'] if d['id'] == 'proxmox'), None)
            if parent:
                return parent, ['/usr/sbin/pct enter '+str(containers[ident])]
        raise ValueError('SSH terminal is unavailable on this device.')

    def available(self, ident):
        try:
            self.target(ident)
            return True
        except ValueError:
            return False

    def diagnostic(self, ident, name):
        # Only these literal commands can cross the SSH boundary. Never include
        # user strings, including the target name, in the remote command.
        commands = {'hostname': 'hostname', 'uptime': 'uptime', 'disk': 'df -h /',
                    'kernel': 'uname -sr', 'clock': 'date -u'}
        if not isinstance(name, str) or name not in commands:
            raise ValueError('Unknown diagnostic')
        argv = self.command(ident, diagnostic=commands[name])
        try:
            result = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, timeout=16, check=True)
        except (OSError, subprocess.SubprocessError):
            raise ValueError('Device command failed or timed out') from None
        return {'stdout': result.stdout[:4096].decode(errors='replace').strip()}

    def command(self, ident, diagnostic=None):
        device, remote = self.target(ident)
        if diagnostic:
            if remote:
                cid = next(int(n) for n in self.config['terminal_containers'] if 'ct-'+str(n) == ident)
                diagnostic = '/usr/sbin/pct exec '+str(cid)+' -- '+diagnostic
            remote = [diagnostic]
        return ['ssh', '-F', '/dev/null', '-T' if diagnostic else '-tt', '-i', self.config['terminal_key'],
            '-o', 'IdentitiesOnly=yes', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes',
            '-o', 'UserKnownHostsFile='+self.config['known_hosts'], '-o', 'ConnectTimeout=8',
            '-o', 'ServerAliveInterval=15', '-o', 'ServerAliveCountMax=3',
            '-o', 'ForwardAgent=no', '-o', 'ClearAllForwardings=yes', '-o', 'EscapeChar=none',
            device['ssh_user']+'@'+device['ip'], *remote]

    def prune(self):
        with self.lock:
            now = time.monotonic()
            stale = [key for key, value in self.sessions.items()
                if now-value.last_seen > (120 if value.closed else 1800)]
            for key in stale:
                self.sessions.pop(key).close()

    def open(self, owner, device, cols=80, rows=24):
        dimensions(cols, rows)
        command = self.command(device)
        with self.lock:
            self.prune()
            existing = next((s for s in self.sessions.values()
                if s.owner == owner and s.device == device and not s.closed), None)
            if existing:
                existing.resize(cols, rows)
                return {'id': existing.id, 'device': device, 'resumed': True}
            if len(self.sessions) >= 16 or sum(s.owner == owner for s in self.sessions.values()) >= 8:
                raise ValueError('Close an existing terminal before opening another.')
            session = TerminalSession(owner, device, command, cols, rows)
            self.sessions[session.id] = session
            return {'id': session.id, 'device': device, 'resumed': False}

    def owned(self, owner, ident):
        with self.lock:
            session = self.sessions.get(ident)
            if not session or session.owner != owner:
                raise ValueError('Terminal session expired. Open a new terminal.')
            return session

    def disconnect(self, owner, ident):
        with self.lock:
            session = self.owned(owner, ident)
            self.sessions.pop(ident)
        session.close()

    def logout(self, owner):
        with self.lock:
            ids = [key for key, value in self.sessions.items() if value.owner == owner]
            for ident in ids:
                self.disconnect(owner, ident)

    def close_all(self):
        with self.lock:
            values = list(self.sessions.values())
            self.sessions.clear()
        for session in values:
            session.close()
