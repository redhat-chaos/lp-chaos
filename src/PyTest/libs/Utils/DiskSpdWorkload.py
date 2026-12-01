'''
DiskSpd disk I/O stress workload for a Windows guest VM.

Installs DiskSpd on the VM, uploads and runs its driver script as a
scheduled task, and manages the workload's start/stop/cleanup lifecycle,
built on top of `WindowsGuestOps`.
'''
import logging
from contextlib import contextmanager
from pathlib import Path
from pathlib import PureWindowsPath
import os
from typing import Generator
from uuid import uuid4

from libs.OpenShift.LP.Virt.VM.VM import VM
from libs.OpenShift.OCP.CLI.OC import OCcli
from libs.OpenShift.LP.Virt.CLI.VirtCtl import VirtCtlCLI
from libs.CustomTypes import NamedDict
from libs.Utils.WindowsGuestOps import WindowsGuestOps

logs = logging.getLogger(__name__)

class DiskSpdWorkload:
    '''
    Manages the DiskSpd stress workload's install, run, and teardown on a VM.

    Installs DiskSpd if missing, uploads its driver script, and starts it as
    a scheduled task via `StartDiskSpd()`. `StopDiskSpd()` and
    `DeleteDiskSpdTask()` stop the process and remove the scheduled task.
    Prefer the `RunDiskSpd()` context manager, which runs these for you and
    guarantees cleanup on exit.
    '''

    def __init__(
        self, 
        name: str, 
        ns: str, 
        oc: OCcli, 
        virtCtl: VirtCtlCLI, 
        fxtCfg: NamedDict,
        sshKeyPath: str | None = None,
    ) -> None:
        '''
        :param name:        VM name identifier.
        :param ns:          Kubernetes namespace.
        :param oc:          OCcli instance.
        :param vc:          VirtCtlCLI instance.
        :param fxtCfg:      Fixture configuration.
        :param sshKeyPath:  Path to SSH private key (default: ~/.ssh/openshift-qe.pem).
        '''
        if sshKeyPath is None:
            sshKeyPath = str(Path.home() / '.ssh' / 'openshift-qe.pem')
        else:
            sshKeyPath = os.path.expanduser(sshKeyPath)

        self.vm = VM(
            name=name,
            ns=ns,
            oc=oc,
            virtCtl=virtCtl,
            **(fxtCfg.fxtInf.gstCfg.usrCrd + {'sshKey': sshKeyPath}),
        )
        self.winVM = WindowsGuestOps(self.vm)
        self.cfg = NamedDict(
            **(fxtCfg.testPars.get('WinStress', {}) or {})
        )
        self.runId = uuid4().hex[:8]
        self.taskName = f'{self.cfg.taskName}-{self.runId}'
        self.diskspdScript = f'{Path(self.cfg.diskspdScript).stem}-{self.runId}.ps1'
        self.diskspdDir = f'{self.cfg.diskspdDir}-{self.runId}'

    def EnsureDiskSpdInstalled(self) -> str | None:
        '''
        Download and extract DiskSpd, verifying successful installation.

        :return: True if DiskSpd is downloaded and exists; False otherwise.
        '''
        diskspdDir = self.diskspdDir
        diskspdExe = self.cfg.diskspdExe
        diskspdArchive = self.cfg.diskspdArchive
        diskspdUrl = self.cfg.diskspdUrl
        try:
            diskspdDir = self.winVM.EnsurePath(diskspdDir)
            logs.info('Checking if DiskSpd already exists...')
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
                f'Get-ChildItem -Path {diskspdDir}/amd64 -Filter {diskspdExe} -Recurse -File'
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

    def StartDiskSpd(self, localScriptPath: Path) -> tuple[bool, str]:
        '''
        Ensure DiskSpd is installed, upload the stress script, and start it
        as a scheduled task.

        :param localScriptPath: Local path to the DiskSpd PowerShell script to
                                 upload and run on the VM.
        :return:
            A `(success, message)` tuple:
              - success: True if the scheduled task was registered and
                         started; False otherwise.
              - message: Empty string on success, otherwise a description of
                         the failure (install, upload, or scheduler error).
        '''
        exePath = self.EnsureDiskSpdInstalled()
        if not exePath:
            return False, "Download Failed"

        diskspdLogs = self.winVM.EnsurePath(f"$env:HOMEDRIVE\\{self.taskName}")
        diskspdVMScript = f"{diskspdLogs}\\{self.diskspdScript}"

        if not diskspdLogs:
            return False, "Not able to ensure diskspd script path"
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
            taskName=self.taskName, 
            scriptPath=diskspdVMScript,
            args=taskArgs
        )
        if not result.success:
            return False, (result.stderr or '').strip() or 'Scheduler command failed'
        if (result.stdout or '').strip() != 'task-start-accepted':
            return False, f'Unexpected scheduler output: {result.stdout!r}'
        return True, ''

    def StopDiskSpd(self) -> bool:
        '''
        Stop the running DiskSpd process, if any.

        :return:    True if DiskSpd was running and was stopped; False if it
                    was not running, or if stopping it failed.
        '''
        res = self.winVM.IsProcRunning(procName=self.cfg.diskspdExe)
        logs.info(f'Result: {res}')
        if not self.winVM.IsProcRunning(procName=self.cfg.diskspdExe):
            logs.warning(f'Process diskspd is not found running')
            return False
        logs.info(f'Process diskspd is found running, stopping...')
        result = self.winVM.StopProcess(procName=self.cfg.diskspdExe)
        return result
        
    def DeleteDiskSpdTask(self) -> bool:
        '''Delete the DiskSpd scheduled task if it exists.'''
        return self.winVM.StopAndUnregisterTask(taskName=self.taskName)

    def CleanupDiskSpd(self) -> bool:
        '''
        Remove this run's DiskSpd install/log directory on the VM.

        :return:    True if the directory was removed or already absent;
                    False on error.
        '''
        return self.winVM.RemoveDirectory(self.diskspdDir)

    @contextmanager
    def RunDiskSpd(self, localScriptPath: Path) -> Generator['DiskSpdWorkload', None, None]:
        '''
        Context manager for DiskSpd lifecycle.

        Automatically triggers DiskSpd and cleans up on exit.

        :param localScriptPath: Script path for the task.
        :yield: Self for use in with block.
        :raises RuntimeError: If DiskSpd trigger fails.
        '''
        try:
            success, errorMsg = self.StartDiskSpd(localScriptPath)
            if not success:
                raise RuntimeError(f'Failed to trigger DiskSpd: {errorMsg}')

            logs.info(f'DiskSpd running')
            yield self

        finally:
            for operation, cleanup in (
                ('delete DiskSpd task', self.DeleteDiskSpdTask),
                ('stop DiskSpd', self.StopDiskSpd),
                ('stop DiskSpd', self.CleanupDiskSpd),
            ):
                try:
                    if not cleanup():
                        logs.warning('DiskSpd cleanup could not %s', operation)
                except Exception:
                    logs.exception('DiskSpd cleanup failed to %s', operation)