"""One lightweight K3s radar collector; health payloads remain on NAS."""
import asyncio
from datetime import datetime,timezone
import json
import logging
import os
from pathlib import Path
import signal
import threading
import time
from uuid import uuid4

from . import radar_collector,radar_esphome
from .kube_lease import LeaseOwner,OwnershipLost,elapsed_time
from .radar_owner import NasOwner
from .storage import data_root,require_nas_path


class Health:
    def __init__(self):
        self._lock=threading.Lock();self.state='starting';self.last_progress=0
        self.durable_reports=0;self.minute_imports=0;self.capture_gaps=0;self.owner=None

    def progress(self,**values):
        with self._lock:
            for key in ('state','durable_reports','minute_imports','capture_gaps'):
                if key in values:setattr(self,key,values[key])
            self.last_progress=elapsed_time()

    def ready(self):
        with self._lock:
            recent=elapsed_time()-self.last_progress<15
            state=self.state
        try:owned=self.owner is not None and self.owner.assert_owner()is True
        except Exception:owned=False
        return bool(owned and recent and state in ('connected','capturing','flushed','recording'))

    def alive(self):
        # A responsive event loop must not conceal a stalled storage worker.
        with self._lock:
            return self.state=='starting' or elapsed_time()-self.last_progress<120

    async def http(self,reader,writer):
        try:
            request=await asyncio.wait_for(reader.readline(),2)
            path=request.split(b' ')[1]if len(request.split(b' '))>=2 else b''
            ok=path==b'/healthz'and self.alive() or path==b'/ready'and self.ready()
            body=b'{"status":"ok"}\n'if ok else b'{"status":"waiting"}\n'
            writer.write(b'HTTP/1.1 '+(b'200 OK'if ok else b'503 Service Unavailable')+b'\r\nContent-Type: application/json\r\nConnection: close\r\nContent-Length: '+str(len(body)).encode()+b'\r\n\r\n'+body)
            await writer.drain()
        except Exception:pass
        finally:writer.close()


def private_error(directory,error):
    """Diagnostics are immutable NAS files; nothing is emitted to pod logs."""
    try:
        target=require_nas_path(directory/'diagnostics');target.mkdir(parents=True,exist_ok=True)
        value=json.dumps({'at':datetime.now(timezone.utc).isoformat(),'error_type':type(error).__name__,
                          'error':str(error)},allow_nan=False).encode()
        with require_nas_path(target/(uuid4().hex+'.json')).open('xb')as out:
            out.write(value);out.flush();os.fsync(out.fileno())
    except Exception:pass


async def serve():
    radar_esphome.protect_runtime();logging.disable(logging.CRITICAL)
    directory=require_nas_path(Path(os.environ.get('HEALTHDB_RADAR_DIR',str(data_root()/'devices/mr60bha2'))))
    profile_path=require_nas_path(Path(os.environ.get('HEALTHDB_RADAR_PROFILE',str(directory/'collector-profile.json'))))
    shutdown=asyncio.Event();loop=asyncio.get_running_loop()
    for sig in (signal.SIGTERM,signal.SIGINT):loop.add_signal_handler(sig,shutdown.set)
    health=Health();server=await asyncio.start_server(health.http,'127.0.0.1',8081,limit=4096)
    try:
        while not shutdown.is_set():
            owner=LeaseOwner.from_service_account(os.environ.get('RADAR_LEASE_NAME','radar-collector'))
            health.owner=owner;nas=NasOwner(directory,owner);renewal=None;capture=None;stopped=None;stop=asyncio.Event()
            try:
                health.progress(state='waiting_lease')
                while not shutdown.is_set()and not await asyncio.to_thread(owner.try_acquire):
                    health.progress(state='waiting_lease')
                    await asyncio.sleep(2)
                if shutdown.is_set():break
                renewal=asyncio.create_task(owner.maintain())
                health.progress(state='waiting_storage')
                while not shutdown.is_set()and not await asyncio.to_thread(nas.acquire):
                    health.progress(state='waiting_storage')
                    owner.assert_owner();await asyncio.sleep(2)
                if shutdown.is_set():break
                while not shutdown.is_set():
                    owner.assert_owner()
                    profile=json.loads(await asyncio.to_thread(radar_collector.read_bounded,profile_path,32768))
                    if not all(radar_collector.profile_gates(profile).values()):
                        raise ValueError('Radar collector profile gates are incomplete')
                    health.progress(state='connecting')
                    stop=asyncio.Event()
                    capture=asyncio.create_task(radar_collector.capture_connection(profile,device_dir=directory,
                        assert_owner=nas.assert_owner,stop_event=stop,writer_factory=nas.open_writer,
                        progress=health.progress))
                    stopped=asyncio.create_task(shutdown.wait())
                    done,_=await asyncio.wait((capture,renewal,stopped),return_when=asyncio.FIRST_COMPLETED)
                    if renewal in done:
                        owner.fence();stop.set();raise OwnershipLost('Radar collector lease ended')
                    if stopped in done:
                        stop.set();await asyncio.wait_for(asyncio.shield(capture),20);break
                    stopped.cancel();await asyncio.gather(stopped,return_exceptions=True)
                    try:capture.result()
                    except Exception as error:
                        health.progress(state='reconnecting');await asyncio.to_thread(private_error,directory,error)
                    capture=None
                    await asyncio.sleep(3)
            except Exception as error:
                health.progress(state='waiting');await asyncio.to_thread(private_error,directory,error)
            finally:
                stop.set()
                if capture is not None and not capture.done():
                    capture.cancel()
                    try:await asyncio.wait_for(asyncio.shield(capture),25)
                    except BaseException:
                        # Never release the NAS lock while an old I/O worker
                        # could still publish. Kubernetes restarts the process.
                        if not capture.done():os._exit(1)
                if capture is not None:
                    await asyncio.gather(capture,return_exceptions=True)
                if stopped is not None:
                    stopped.cancel();await asyncio.gather(stopped,return_exceptions=True)
                owner.fence()
                if renewal is not None:
                    renewal.cancel();await asyncio.gather(renewal,return_exceptions=True)
                nas.close();health.owner=None
            if not shutdown.is_set():await asyncio.sleep(3)
    finally:server.close();await server.wait_closed()


def main():
    try:asyncio.run(serve());return 0
    except BaseException:return 1


if __name__=='__main__':raise SystemExit(main())
