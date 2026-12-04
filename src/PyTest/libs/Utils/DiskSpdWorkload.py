'''
DiskSpd disk I/O stress workload for a Windows guest VM.

Installs DiskSpd on the VM, uploads and runs its driver script as a
scheduled task, and manages the workload's start/stop/cleanup lifecycle,
built on top of `WindowsGuestOps`.
'''
import dataclasses
import logging
from contextlib import contextmanager
from pathlib import Path
from pathlib import PureWindowsPath
import os
from typing import Generator
from uuid import uuid4
import time

from libs.OpenShift.LP.Virt.VM.VM import VM
from libs.OpenShift.OCP.CLI.OC import OCcli
from libs.OpenShift.LP.Virt.CLI.VirtCtl import VirtCtlCLI
from libs.CustomTypes import NamedDict
from libs.Utils.WindowsGuestOps import WindowsGuestOps

logs = logging.getLogger(__name__)


@dataclasses.dataclass(frozen=True)
class _RunContext:
    '''Per-run identifiers, generated fresh by each `RunDiskSpd()` call.'''
    runId: str
    taskName: str
    diskspdScript: str
    diskspdDir: str


class DiskSpdWorkload:
    '''
    Manages the DiskSpd stress workload's install, run, and teardown on a VM.

    `RunDiskSpd()` is the sole public entry point: it generates a fresh
    unique task name, script name, and install/log directory for the run,
    installs DiskSpd if missing, uploads its driver script, starts it as a
    scheduled task, and guarantees cleanup (stop process, delete task,
    remove install directory) on exit. Safe to call concurrently on the
    same instance, since no per-run state is stored on `self`.
    '''

    def __init__(
        self,
        name: str,
        ns: str,
        oc: OCcli,
        virtCtl: VirtCtlCLI,
        fxtCfg: NamedDict,
    ) -> None:
        '''
        :param name:        VM name identifier.
        :param ns:          Kubernetes namespace.
        :param oc:          OCcli instance.
        :param virtCtl:     VirtCtlCLI instance.
        :param fxtCfg:      Fixture configuration. SSH key is read from
                            `fxtCfg.fxtInf.gstCfg.usrCrd.sshKey.prv`, falling
                            back to `~/.ssh/openshift-qe.pem` if not set.
        '''
        usrCrd = fxtCfg.fxtInf.gstCfg.get('usrCrd') or NamedDict()
        sshKeyPath = usrCrd.get('sshKey', {}).get('prv')
        if sshKeyPath is None:
            sshKeyPath = str(Path.home() / '.ssh' / 'openshift-qe.pem')
        else:
            sshKeyPath = os.path.expanduser(sshKeyPath)

        self.vm = VM(
            name=name,
            ns=ns,
            oc=oc,
            virtCtl=virtCtl,
            **(usrCrd + {'sshKey': sshKeyPath}),
        )
        self.winVM = WindowsGuestOps(self.vm)
        self.cfg = NamedDict(
            **(fxtCfg.testPars.get('WinStress', {}) or {})
        )

    def _EnsureDiskSpdInstalled(self, run: _RunContext) -> str | None:
        '''
        Download and extract DiskSpd, verifying successful installation.

        :param run: Per-run identifiers from `RunDiskSpd()`.
        :return:    True if DiskSpd is downloaded and exists; False otherwise.
        '''
        diskspdDir = run.diskspdDir
        diskspdExe = self.cfg.diskspdExe
        diskspdArchive = self.cfg.diskspdArchive
        diskspdUrl = self.cfg.diskspdUrl
        try:
            diskspdDir = self.winVM.EnsurePath(diskspdDir)
            if diskspdDir is None:
                logs.error(f'Error while ensuring: "{diskspdDir}"')
                return diskspdDir
            logs.info('Checking if DiskSpd executable already exists...')
            result = self.vm.ssh.RunPowerShell(
                    f'Get-ChildItem -Path {diskspdDir} -Filter {diskspdExe} -Recurse -File'
                    f'| Select-Object -ExpandProperty FullName'
                )
            if result.success and result.stdout.strip():
                logs.info(f'DiskSpd executable already exists: {result.stdout.strip()}')
                return result.stdout.strip()

            logs.info('DiskSpd not found, downloading...')
            result = self.winVM.DownloadUtility(
                diskspdUrl,
                diskspdDir,
            )
            if not result:
                logs.error('Failed to download DiskSpd')
                return None

            logs.info('Extracting DiskSpd...')
            archivePath = PureWindowsPath(diskspdDir) / diskspdArchive
            result = self.winVM.ExtractArchive(archivePath)
            if not result:
                logs.error(f'Failed to extract DiskSpd')
                return None

            logs.info('Verifying DiskSpd executable...')
            result = self.vm.ssh.RunPowerShell(
                f'Get-ChildItem -Path "{diskspdDir}/amd64" -Filter "{diskspdExe}" -Recurse -File'
                f'| Select-Object -ExpandProperty FullName'
            )
            if not result.success :
                logs.error(f'DiskSpd verification failed: executable not found at {diskspdDir}')
                return None
            exePath = result.stdout.strip()
            result = self.vm.ssh.RunPowerShell(
                f'Test-Path -Path "{exePath}" -PathType Leaf'
            )
            if not result.success or result.stdout.strip().lower() == 'false':
                logs.error(f'DiskSpd verification failed: executable not found at {diskspdDir}')
                return None
            logs.info('DiskSpd successfully downloaded and verified')
            return exePath
        except Exception as error:
            logs.error(f'Unexpected error downloading DiskSpd: {error}')
            return None

    def _StartDiskSpd(self, run: _RunContext, localScriptPath: Path) -> tuple[bool, str]:
        '''
        Ensure DiskSpd is installed, upload the stress script, and start it
        as a scheduled task.

        :param run:              Per-run identifiers from `RunDiskSpd()`.
        :param localScriptPath:  Local path to the DiskSpd PowerShell script
                                  to upload and run on the VM.
        :return:
            A `(success, message)` tuple:
              - success: True if the scheduled task was registered and
                         started; False otherwise.
              - message: Empty string on success, otherwise a description of
                         the failure (install, upload, or scheduler error).
        '''
        exePath = self._EnsureDiskSpdInstalled(run)
        if not exePath:
            return False, "Download Failed"

        diskspdLogs = self.winVM.EnsurePath(f'{run.diskspdDir}')
        if not diskspdLogs:
            return False, "Not able to ensure diskspd script path"
        diskspdVMScript = f"{diskspdLogs}\\{run.diskspdScript}"
        logs.info(f'Ensured diskspd script path:{diskspdVMScript}')
        if not self.winVM.SendFile(
            sourceFilePath=localScriptPath,
            destFilePath=diskspdVMScript,
            verify=True
        ):
            return False, "Trigger script upload failed"

        taskArgs = f'-DiskSpdExePath `"{exePath}`" -TestBaseDir `"{diskspdLogs}`" '
        extraArgs = self.cfg.get('taskArgs')
        taskArgs = f'{taskArgs} {extraArgs}' if extraArgs else taskArgs
        result = self.winVM.RegisterAndStartTask(
            taskName=run.taskName,
            scriptPath=diskspdVMScript,
            args=taskArgs
        )
        if not result.success:
            return False, (result.stderr or '').strip() or 'Scheduler command failed'
        if (result.stdout or '').strip() != 'task-start-accepted':
            return False, f'Unexpected scheduler output: {result.stdout!r}'

        pids = None
        for _ in range(5):
            pids = self.winVM.FindProcessIdsByCommandLine(
                procName=self.cfg.diskspdExe,
                commandLineContains=run.runId,
            )
            if pids:
                break
            if pids is None:
                break  # lookup command itself failed; retrying won't help
            time.sleep(1)  # task launched; diskspd.exe may not have started yet

        if pids is None:
            return False, f"Unable to verify diskspd process in guest"
        if not pids:
            return False, 'DiskSpd process did not start in guest'
        if len(pids) > 1:
            return False, f'Found {len(pids)} diskspd processes triggered, expected 1'
        logs.info(f'Found diskspd process triggered pid: {pids}')
        return True, ''

    def _StopDiskSpd(self, run: _RunContext) -> bool:
        '''
        Stop this run's DiskSpd process, if any.

        Identifies the process by this run's unique run ID embedded in its
        command line (via the per-run test file path), so concurrent runs
        on the same VM are never affected by each other's cleanup.

        :param run: Per-run identifiers from `RunDiskSpd()`.
        :return:    True if this run's process was stopped, or was not
                    running (nothing to stop); False on error.
        '''
        return self.winVM.StopProcessByCommandLine(
            procName=self.cfg.diskspdExe,
            commandLineContains=run.runId,
        )

    def _DeleteDiskSpdTask(self, run: _RunContext) -> bool:
        '''
        Delete the DiskSpd scheduled task if it exists.

        :param run: Per-run identifiers from `RunDiskSpd()`.
        '''
        return self.winVM.StopAndUnregisterTask(taskName=run.taskName)

    def _CleanupDiskSpd(self, run: _RunContext) -> bool:
        '''
        Remove this run's DiskSpd install/log directory on the VM.

        :param run: Per-run identifiers from `RunDiskSpd()`.
        :return:    True if the directory was removed or already absent;
                    False on error.
        '''
        return self.winVM.RemoveDirectory(run.diskspdDir)

    @contextmanager
    def RunDiskSpd(self, localScriptPath: Path) -> Generator['DiskSpdWorkload', None, None]:
        '''
        Context manager for DiskSpd lifecycle.

        Generates a fresh run ID for this invocation's task name, script
        name, and install/log directory, then triggers DiskSpd and cleans
        up on exit. Each call is self-contained and safe to run concurrently
        with other `RunDiskSpd()` calls on the same instance.

        :param localScriptPath: Script path for the task.
        :yield: Self for use in with block.
        :raises RuntimeError: If DiskSpd trigger fails.
        '''
        runId = uuid4().hex[:8]
        run = _RunContext(
            runId=runId,
            taskName=f'{self.cfg.taskName}-{runId}',
            diskspdScript=f'{Path(self.cfg.diskspdScript).stem}-{runId}.ps1',
            diskspdDir=f'{self.cfg.diskspdDir}-{runId}',
        )
        try:
            success, errorMsg = self._StartDiskSpd(run, localScriptPath)
            if not success:
                raise RuntimeError(f'Failed to trigger DiskSpd: {errorMsg}')

            logs.info(f'DiskSpd running')
            yield self

        finally:
            for operation, cleanup in (
                ('delete DiskSpd task', lambda: self._DeleteDiskSpdTask(run)),
                ('stop DiskSpd', lambda: self._StopDiskSpd(run)),
                ('clean up DiskSpd directory', lambda: self._CleanupDiskSpd(run)),
            ):
                try:
                    if not cleanup():
                        logs.warning('DiskSpd cleanup could not %s', operation)
                except Exception:
                    logs.exception('DiskSpd cleanup failed to %s', operation)
