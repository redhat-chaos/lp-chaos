import logging
import os
from pathlib import Path, PureWindowsPath
from typing import NamedTuple
from unittest import mock

import pytest

import libs.Utils.DiskSpdWorkload as MUT
from libs.CustomTypes import NamedDict
from libs.Utils.CmdExec import CmdRes


class WorkloadContext(NamedTuple):
    workload: MUT.DiskSpdWorkload
    vm: mock.Mock
    winVM: mock.Mock
    cfg: NamedDict


def NewFxtCfg(**winStressOverrides: object) -> NamedDict:
    return NamedDict(
        fxtInf=NamedDict(gstCfg=NamedDict(usrCrd=NamedDict(sshUsr='qa-usr'))),
        testPars=NamedDict(WinStress=NamedDict(**{
            'diskspdDir': '$env:HOMEDRIVE\\DiskSpd',
            'diskspdExe': 'diskspd.exe',
            'diskspdArchive': 'DiskSpd.zip',
            'diskspdUrl': 'https://example.com/diskspd.zip',
            'diskspdScript': 'diskspd--stress.ps1',
            'taskName': 'DiskSpd',
            'taskArgs': '-Threads 8',
            **winStressOverrides,
        })),
    )


def NewWorkload(
    monkeypatch: pytest.MonkeyPatch,
    fxtCfg: NamedDict | None = None,
    sshKeyPath: str | None = None,
) -> WorkloadContext:
    vm = mock.Mock(name='vm')
    vm.ssh = mock.Mock(name='ssh')
    vmClass = mock.Mock(return_value=vm)
    winVM = mock.Mock(name='winVM')
    winVMClass = mock.Mock(return_value=winVM)
    monkeypatch.setattr(MUT, 'VM', vmClass)
    monkeypatch.setattr(MUT, 'WindowsGuestOps', winVMClass)
    fxtCfg = fxtCfg if (fxtCfg is not None) else NewFxtCfg()

    workload = MUT.DiskSpdWorkload(
        name='vm-test',
        ns='stress-ns',
        oc=mock.Mock(name='oc'),
        virtCtl=mock.Mock(name='virtCtl'),
        fxtCfg=fxtCfg,
        **({'sshKeyPath': sshKeyPath} if (sshKeyPath is not None) else {}),
    )
    return WorkloadContext(workload, vm, winVM, workload.cfg)


@pytest.fixture(name='workload')
def Workload(monkeypatch: pytest.MonkeyPatch) -> WorkloadContext:
    return NewWorkload(monkeypatch)


def test_Init_DefaultSSHKeyUsesHomeDirectory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = NewWorkload(monkeypatch)

    expectedKey = str(Path.home() / '.ssh' / 'openshift-qe.pem')
    assert (MUT.VM.call_args.kwargs['sshKey'] == expectedKey)
    assert (MUT.VM.call_args.kwargs['sshUsr'] == 'qa-usr')
    assert (ctx.vm is MUT.VM.return_value)


def test_Init_ExpandsProvidedSSHKeyPath(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    NewWorkload(monkeypatch, sshKeyPath='~/custom-key.pem')

    expectedKey = os.path.expanduser('~/custom-key.pem')
    assert (MUT.VM.call_args.kwargs['sshKey'] == expectedKey)


def test_Init_BuildsWindowsGuestOpsWithConstructedVMAndMergesTestPars(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fxtCfg = NewFxtCfg(taskName='CustomTask')

    ctx = NewWorkload(monkeypatch, fxtCfg=fxtCfg)

    MUT.WindowsGuestOps.assert_called_once_with(ctx.vm)
    assert (ctx.workload.vm is ctx.vm)
    assert (ctx.workload.winVM is MUT.WindowsGuestOps.return_value)
    assert (ctx.workload.cfg == fxtCfg.testPars.WinStress)
    assert (ctx.workload.cfg.taskName == 'CustomTask')


def test_EnsureDiskSpdInstalled_ReturnsExistingExePathWithoutDownloading(
    workload: WorkloadContext,
) -> None:
    workload.winVM.EnsurePath.return_value = 'C:\\DiskSpd'
    workload.vm.ssh.RunPowerShell.return_value = CmdRes(
        'C:\\Tools\\stress-tool.exe\n', '', 0, True,
    )

    result = workload.workload.EnsureDiskSpdInstalled()

    assert (result == 'C:\\Tools\\stress-tool.exe')
    workload.vm.ssh.RunPowerShell.assert_called_once()
    workload.winVM.DownloadUtility.assert_not_called()
    workload.winVM.ExtractArchive.assert_not_called()


def test_EnsureDiskSpdInstalled_DownloadsExtractsAndVerifiesWhenMissing(
    workload: WorkloadContext,
) -> None:
    workload.winVM.EnsurePath.return_value = 'C:\\DiskSpd'
    notFound = CmdRes('', '', 0, True)
    verifyFound = CmdRes('C:\\Tools\\stress-tool.exe\n', '', 0, True)
    testPathTrue = CmdRes('True\n', '', 0, True)
    workload.vm.ssh.RunPowerShell.side_effect = [notFound, verifyFound, testPathTrue]
    workload.winVM.DownloadUtility.return_value = True
    workload.winVM.ExtractArchive.return_value = True

    result = workload.workload.EnsureDiskSpdInstalled()

    assert (result == 'C:\\Tools\\stress-tool.exe')
    workload.winVM.DownloadUtility.assert_called_once_with(
        workload.cfg.diskspdUrl, 'C:\\DiskSpd',
    )
    workload.winVM.ExtractArchive.assert_called_once_with(
        PureWindowsPath('C:\\DiskSpd') / workload.cfg.diskspdArchive,
    )
    assert (workload.vm.ssh.RunPowerShell.call_count == 3)


def test_EnsureDiskSpdInstalled_ReturnsNoneWhenDownloadFails(
    workload: WorkloadContext,
) -> None:
    workload.winVM.EnsurePath.return_value = 'C:\\DiskSpd'
    workload.vm.ssh.RunPowerShell.return_value = CmdRes('', '', 0, True)
    workload.winVM.DownloadUtility.return_value = False

    assert (workload.workload.EnsureDiskSpdInstalled() is None)
    workload.winVM.ExtractArchive.assert_not_called()


def test_EnsureDiskSpdInstalled_ReturnsNoneWhenExtractFails(
    workload: WorkloadContext,
) -> None:
    workload.winVM.EnsurePath.return_value = 'C:\\DiskSpd'
    workload.vm.ssh.RunPowerShell.return_value = CmdRes('', '', 0, True)
    workload.winVM.DownloadUtility.return_value = True
    workload.winVM.ExtractArchive.return_value = False

    assert (workload.workload.EnsureDiskSpdInstalled() is None)


def test_EnsureDiskSpdInstalled_ReturnsNoneWhenVerificationListingFails(
    workload: WorkloadContext,
) -> None:
    workload.winVM.EnsurePath.return_value = 'C:\\DiskSpd'
    notFound = CmdRes('', '', 0, True)
    verifyFailed = CmdRes('', 'boom', 1, False)
    workload.vm.ssh.RunPowerShell.side_effect = [notFound, verifyFailed]
    workload.winVM.DownloadUtility.return_value = True
    workload.winVM.ExtractArchive.return_value = True

    assert (workload.workload.EnsureDiskSpdInstalled() is None)


def test_EnsureDiskSpdInstalled_ReturnsNoneWhenFinalTestPathFalse(
    workload: WorkloadContext,
) -> None:
    workload.winVM.EnsurePath.return_value = 'C:\\DiskSpd'
    notFound = CmdRes('', '', 0, True)
    verifyFound = CmdRes('C:\\Tools\\stress-tool.exe\n', '', 0, True)
    testPathFalse = CmdRes('False\n', '', 0, True)
    workload.vm.ssh.RunPowerShell.side_effect = [notFound, verifyFound, testPathFalse]
    workload.winVM.DownloadUtility.return_value = True
    workload.winVM.ExtractArchive.return_value = True

    assert (workload.workload.EnsureDiskSpdInstalled() is None)


def test_EnsureDiskSpdInstalled_ReturnsNoneOnUnexpectedException(
    workload: WorkloadContext,
) -> None:
    workload.winVM.EnsurePath.side_effect = RuntimeError('boom')

    assert (workload.workload.EnsureDiskSpdInstalled() is None)


def test_StartDiskSpd_ReturnsFalseWhenInstallFails(
    workload: WorkloadContext,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        workload.workload, 'EnsureDiskSpdInstalled', mock.Mock(return_value=None),
    )

    result = workload.workload.StartDiskSpd(Path('/local/diskspd--stress.ps1'))

    assert (result == (False, 'Download Failed'))
    workload.winVM.EnsurePath.assert_not_called()


def test_StartDiskSpd_ReturnsFalseWhenEnsurePathFails(
    workload: WorkloadContext,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        workload.workload, 'EnsureDiskSpdInstalled',
        mock.Mock(return_value='C:\\Tools\\stress-tool.exe'),
    )
    workload.winVM.EnsurePath.return_value = None

    result = workload.workload.StartDiskSpd(Path('/local/diskspd--stress.ps1'))

    assert (result == (False, 'Not able to ensure diskspd script path'))
    workload.winVM.SendFile.assert_not_called()


def test_StartDiskSpd_ReturnsFalseWhenSendFileFails(
    workload: WorkloadContext,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        workload.workload, 'EnsureDiskSpdInstalled',
        mock.Mock(return_value='C:\\Tools\\stress-tool.exe'),
    )
    workload.winVM.EnsurePath.return_value = 'C:\\DiskSpd\\diskspd--stress.ps1'
    workload.winVM.SendFile.return_value = False

    result = workload.workload.StartDiskSpd(Path('/local/diskspd--stress.ps1'))

    assert (result == (False, 'Trigger script upload failed'))
    workload.winVM.RegisterAndStartTask.assert_not_called()


@pytest.mark.parametrize('success,stderr', [(True, ''), (False, 'boom')])
def test_StartDiskSpd_ReturnsResultFromRegisterAndStartTask(
    workload: WorkloadContext,
    monkeypatch: pytest.MonkeyPatch,
    success: bool,
    stderr: str,
) -> None:
    localScript = Path('/local/diskspd--stress.ps1')
    exePath = 'C:\\Tools\\stress-tool.exe'
    diskspdLogs = 'C:\\DiskSpd\\Logs'
    monkeypatch.setattr(
        workload.workload, 'EnsureDiskSpdInstalled',
        mock.Mock(return_value=exePath),
    )
    workload.winVM.EnsurePath.return_value = diskspdLogs
    workload.winVM.SendFile.return_value = True
    stdout = 'task-start-accepted\n' if success else ''
    workload.winVM.RegisterAndStartTask.return_value = CmdRes(
        stdout, stderr, (0 if success else 1), success,
    )
    diskspdVMScript = f'{diskspdLogs}\\{workload.workload.diskspdScript}'
    expectedArgs = f'-DiskSpdExePath `"{exePath}`" -TestBaseDir `"{diskspdLogs}`" '
    expectedArgs = (
        f'{expectedArgs} {workload.cfg.taskArgs}'
        if workload.cfg.taskArgs else expectedArgs
    )

    result = workload.workload.StartDiskSpd(localScript)

    assert (result == (success, ('' if success else stderr)))
    workload.winVM.EnsurePath.assert_called_once_with(
        f'$env:HOMEDRIVE\\{workload.workload.taskName}',
    )
    workload.winVM.SendFile.assert_called_once_with(
        sourceFilePath=localScript,
        destFilePath=diskspdVMScript,
        verify=True,
    )
    workload.winVM.RegisterAndStartTask.assert_called_once_with(
        taskName=workload.workload.taskName,
        scriptPath=diskspdVMScript,
        args=expectedArgs,
    )


def test_StartDiskSpd_ReturnsFalseWhenSchedulerOutputUnexpected(
    workload: WorkloadContext,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        workload.workload, 'EnsureDiskSpdInstalled',
        mock.Mock(return_value='C:\\Tools\\stress-tool.exe'),
    )
    workload.winVM.EnsurePath.return_value = 'C:\\DiskSpd\\diskspd--stress.ps1'
    workload.winVM.SendFile.return_value = True
    workload.winVM.RegisterAndStartTask.return_value = CmdRes(
        'unexpected-output\n', '', 0, True,
    )

    result = workload.workload.StartDiskSpd(Path('/local/diskspd--stress.ps1'))

    assert (result == (
        False, "Unexpected scheduler output: 'unexpected-output\\n'",
    ))


def test_StopDiskSpd_ReturnsFalseWhenProcessNotRunning(
    workload: WorkloadContext,
) -> None:
    workload.winVM.IsProcRunning.return_value = False

    assert (workload.workload.StopDiskSpd() is False)
    workload.winVM.IsProcRunning.assert_called_with(procName=workload.cfg.diskspdExe)
    workload.winVM.StopProcess.assert_not_called()


def test_StopDiskSpd_StopsProcessWhenRunning(
    workload: WorkloadContext,
) -> None:
    workload.winVM.IsProcRunning.return_value = True
    workload.winVM.StopProcess.return_value = True

    assert (workload.workload.StopDiskSpd() is True)
    workload.winVM.IsProcRunning.assert_called_with(procName=workload.cfg.diskspdExe)
    workload.winVM.StopProcess.assert_called_once_with(procName=workload.cfg.diskspdExe)


def test_DeleteDiskSpdTask_DelegatesToWinVM(workload: WorkloadContext) -> None:
    workload.winVM.StopAndUnregisterTask.return_value = True

    assert (workload.workload.DeleteDiskSpdTask() is True)
    workload.winVM.StopAndUnregisterTask.assert_called_once_with(
        taskName=workload.workload.taskName,
    )


def test_CleanupDiskSpd_DelegatesToWinVM(workload: WorkloadContext) -> None:
    workload.winVM.RemoveDirectory.return_value = True

    assert (workload.workload.CleanupDiskSpd() is True)
    workload.winVM.RemoveDirectory.assert_called_once_with(
        workload.workload.diskspdDir,
    )


def test_RunDiskSpd_YieldsSelfAndCleansUpOnSuccess(
    workload: WorkloadContext,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scriptPath = Path('/local/diskspd--stress.ps1')
    startDiskSpd = mock.Mock(return_value=(True, ''))
    stopDiskSpd = mock.Mock(return_value=True)
    deleteTask = mock.Mock(return_value=True)
    cleanupDiskSpd = mock.Mock(return_value=True)
    monkeypatch.setattr(workload.workload, 'StartDiskSpd', startDiskSpd)
    monkeypatch.setattr(workload.workload, 'StopDiskSpd', stopDiskSpd)
    monkeypatch.setattr(workload.workload, 'DeleteDiskSpdTask', deleteTask)
    monkeypatch.setattr(workload.workload, 'CleanupDiskSpd', cleanupDiskSpd)

    with workload.workload.RunDiskSpd(scriptPath) as yielded:
        assert (yielded is workload.workload)

    startDiskSpd.assert_called_once_with(scriptPath)
    stopDiskSpd.assert_called_once_with()
    deleteTask.assert_called_once_with()
    cleanupDiskSpd.assert_called_once_with()


def test_RunDiskSpd_RaisesRuntimeErrorWhenStartFailsButStillCleansUp(
    workload: WorkloadContext,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        workload.workload, 'StartDiskSpd', mock.Mock(return_value=(False, 'boom')),
    )
    stopDiskSpd = mock.Mock(return_value=True)
    deleteTask = mock.Mock(return_value=True)
    cleanupDiskSpd = mock.Mock(return_value=True)
    monkeypatch.setattr(workload.workload, 'StopDiskSpd', stopDiskSpd)
    monkeypatch.setattr(workload.workload, 'DeleteDiskSpdTask', deleteTask)
    monkeypatch.setattr(workload.workload, 'CleanupDiskSpd', cleanupDiskSpd)

    with pytest.raises(RuntimeError, match='Failed to trigger DiskSpd: boom'):
        with workload.workload.RunDiskSpd(Path('/local/script.ps1')):
            pass

    stopDiskSpd.assert_called_once_with()
    deleteTask.assert_called_once_with()
    cleanupDiskSpd.assert_called_once_with()


def test_RunDiskSpd_CleansUpAndPropagatesExceptionInsideWithBlock(
    workload: WorkloadContext,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        workload.workload, 'StartDiskSpd', mock.Mock(return_value=(True, '')),
    )
    stopDiskSpd = mock.Mock(return_value=True)
    deleteTask = mock.Mock(return_value=True)
    cleanupDiskSpd = mock.Mock(return_value=True)
    monkeypatch.setattr(workload.workload, 'StopDiskSpd', stopDiskSpd)
    monkeypatch.setattr(workload.workload, 'DeleteDiskSpdTask', deleteTask)
    monkeypatch.setattr(workload.workload, 'CleanupDiskSpd', cleanupDiskSpd)
    error = ValueError('inside with')

    with pytest.raises(ValueError) as raised:
        with workload.workload.RunDiskSpd(Path('/local/script.ps1')):
            raise error

    assert (raised.value is error)
    stopDiskSpd.assert_called_once_with()
    deleteTask.assert_called_once_with()
    cleanupDiskSpd.assert_called_once_with()


def test_RunDiskSpd_LogsWarningWhenCleanupStepReturnsFalse(
    workload: WorkloadContext,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(
        workload.workload, 'StartDiskSpd', mock.Mock(return_value=(True, '')),
    )
    monkeypatch.setattr(
        workload.workload, 'StopDiskSpd', mock.Mock(return_value=False),
    )
    deleteTask = mock.Mock(return_value=True)
    cleanupDiskSpd = mock.Mock(return_value=True)
    monkeypatch.setattr(workload.workload, 'DeleteDiskSpdTask', deleteTask)
    monkeypatch.setattr(workload.workload, 'CleanupDiskSpd', cleanupDiskSpd)

    with caplog.at_level(logging.WARNING, logger=MUT.logs.name):
        with workload.workload.RunDiskSpd(Path('/local/script.ps1')):
            pass

    deleteTask.assert_called_once_with()
    cleanupDiskSpd.assert_called_once_with()
    assert any(('stop DiskSpd' in message) for message in caplog.messages)


def test_RunDiskSpd_LogsExceptionWhenCleanupStepRaises(
    workload: WorkloadContext,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(
        workload.workload, 'StartDiskSpd', mock.Mock(return_value=(True, '')),
    )
    monkeypatch.setattr(
        workload.workload, 'StopDiskSpd',
        mock.Mock(side_effect=RuntimeError('stop boom')),
    )
    deleteTask = mock.Mock(return_value=True)
    cleanupDiskSpd = mock.Mock(return_value=True)
    monkeypatch.setattr(workload.workload, 'DeleteDiskSpdTask', deleteTask)
    monkeypatch.setattr(workload.workload, 'CleanupDiskSpd', cleanupDiskSpd)

    with caplog.at_level(logging.ERROR, logger=MUT.logs.name):
        with workload.workload.RunDiskSpd(Path('/local/script.ps1')):
            pass

    deleteTask.assert_called_once_with()
    cleanupDiskSpd.assert_called_once_with()
    assert any(('stop DiskSpd' in message) for message in caplog.messages)
