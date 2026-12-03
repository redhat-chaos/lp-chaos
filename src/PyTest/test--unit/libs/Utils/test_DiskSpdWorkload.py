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
        fxtInf=NamedDict(gstCfg=NamedDict(usrCrd=NamedDict(
            sshUsr='qa-usr',
            sshKey=NamedDict(prv='/fake/id_ed25519', pub='/fake/id_ed25519.pub'),
        ))),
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


def NewRunContext(**overrides: object) -> MUT._RunContext:
    return MUT._RunContext(**{
        'runId': 'aabbccdd',
        'taskName': 'DiskSpd-aabbccdd',
        'diskspdScript': 'diskspd--stress-aabbccdd.ps1',
        'diskspdDir': '$env:HOMEDRIVE\\DiskSpd-aabbccdd',
        **overrides,
    })


def NewWorkload(
    monkeypatch: pytest.MonkeyPatch,
    fxtCfg: NamedDict | None = None,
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
    )
    return WorkloadContext(workload, vm, winVM, workload.cfg)


@pytest.fixture(name='workload')
def Workload(monkeypatch: pytest.MonkeyPatch) -> WorkloadContext:
    return NewWorkload(monkeypatch)


def test_Init_UsesSSHKeyFromFxtCfgWhenProvided(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fxtCfg = NamedDict(
        fxtInf=NamedDict(gstCfg=NamedDict(usrCrd=NamedDict(
            sshUsr='qa-usr',
            sshKey=NamedDict(prv='~/custom-key.pem', pub='~/custom-key.pub'),
        ))),
        testPars=NamedDict(WinStress=NamedDict()),
    )

    ctx = NewWorkload(monkeypatch, fxtCfg=fxtCfg)

    expectedKey = os.path.expanduser('~/custom-key.pem')
    assert (MUT.VM.call_args.kwargs['sshKey'] == expectedKey)
    assert (MUT.VM.call_args.kwargs['sshUsr'] == 'qa-usr')
    assert (ctx.vm is MUT.VM.return_value)


def test_Init_DefaultSSHKeyUsesHomeDirectoryWhenSshKeyMissing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fxtCfg = NamedDict(
        fxtInf=NamedDict(gstCfg=NamedDict(usrCrd=NamedDict(sshUsr='qa-usr'))),
        testPars=NamedDict(WinStress=NamedDict()),
    )

    NewWorkload(monkeypatch, fxtCfg=fxtCfg)

    expectedKey = str(Path.home() / '.ssh' / 'openshift-qe.pem')
    assert (MUT.VM.call_args.kwargs['sshKey'] == expectedKey)
    assert (MUT.VM.call_args.kwargs['sshUsr'] == 'qa-usr')


def test_Init_DefaultSSHKeyUsesHomeDirectoryWhenUsrCrdMissing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fxtCfg = NamedDict(
        fxtInf=NamedDict(gstCfg=NamedDict()),
        testPars=NamedDict(WinStress=NamedDict()),
    )

    NewWorkload(monkeypatch, fxtCfg=fxtCfg)

    expectedKey = str(Path.home() / '.ssh' / 'openshift-qe.pem')
    assert (MUT.VM.call_args.kwargs['sshKey'] == expectedKey)
    assert ('sshUsr' not in MUT.VM.call_args.kwargs)


def test_Init_PassesInjectedOCAndVirtCtlAndNsStraightToVM(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    vm = mock.Mock(name='vm')
    vmClass = mock.Mock(return_value=vm)
    monkeypatch.setattr(MUT, 'VM', vmClass)
    monkeypatch.setattr(MUT, 'WindowsGuestOps', mock.Mock())
    oc = mock.Mock(name='oc')
    virtCtl = mock.Mock(name='virtCtl')

    MUT.DiskSpdWorkload(
        name='vm-test',
        ns='custom-ns',
        oc=oc,
        virtCtl=virtCtl,
        fxtCfg=NewFxtCfg(),
    )

    assert (vmClass.call_args.kwargs['ns'] == 'custom-ns')
    assert (vmClass.call_args.kwargs['oc'] is oc)
    assert (vmClass.call_args.kwargs['virtCtl'] is virtCtl)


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


def test__EnsureDiskSpdInstalled_ReturnsExistingExePathWithoutDownloading(
    workload: WorkloadContext,
) -> None:
    workload.winVM.EnsurePath.return_value = 'C:\\DiskSpd'
    workload.vm.ssh.RunPowerShell.return_value = CmdRes(
        'C:\\Tools\\stress-tool.exe\n', '', 0, True,
    )

    result = workload.workload._EnsureDiskSpdInstalled(NewRunContext())

    assert (result == 'C:\\Tools\\stress-tool.exe')
    workload.vm.ssh.RunPowerShell.assert_called_once()
    workload.winVM.DownloadUtility.assert_not_called()
    workload.winVM.ExtractArchive.assert_not_called()


def test__EnsureDiskSpdInstalled_DownloadsExtractsAndVerifiesWhenMissing(
    workload: WorkloadContext,
) -> None:
    workload.winVM.EnsurePath.return_value = 'C:\\DiskSpd'
    notFound = CmdRes('', '', 0, True)
    verifyFound = CmdRes('C:\\Tools\\stress-tool.exe\n', '', 0, True)
    testPathTrue = CmdRes('True\n', '', 0, True)
    workload.vm.ssh.RunPowerShell.side_effect = [notFound, verifyFound, testPathTrue]
    workload.winVM.DownloadUtility.return_value = True
    workload.winVM.ExtractArchive.return_value = True

    result = workload.workload._EnsureDiskSpdInstalled(NewRunContext())

    assert (result == 'C:\\Tools\\stress-tool.exe')
    workload.winVM.DownloadUtility.assert_called_once_with(
        workload.cfg.diskspdUrl, 'C:\\DiskSpd',
    )
    workload.winVM.ExtractArchive.assert_called_once_with(
        PureWindowsPath('C:\\DiskSpd') / workload.cfg.diskspdArchive,
    )
    assert (workload.vm.ssh.RunPowerShell.call_count == 3)


def test__EnsureDiskSpdInstalled_ReturnsNoneWhenDownloadFails(
    workload: WorkloadContext,
) -> None:
    workload.winVM.EnsurePath.return_value = 'C:\\DiskSpd'
    workload.vm.ssh.RunPowerShell.return_value = CmdRes('', '', 0, True)
    workload.winVM.DownloadUtility.return_value = False

    assert (workload.workload._EnsureDiskSpdInstalled(NewRunContext()) is None)
    workload.winVM.ExtractArchive.assert_not_called()


def test__EnsureDiskSpdInstalled_ReturnsNoneWhenExtractFails(
    workload: WorkloadContext,
) -> None:
    workload.winVM.EnsurePath.return_value = 'C:\\DiskSpd'
    workload.vm.ssh.RunPowerShell.return_value = CmdRes('', '', 0, True)
    workload.winVM.DownloadUtility.return_value = True
    workload.winVM.ExtractArchive.return_value = False

    assert (workload.workload._EnsureDiskSpdInstalled(NewRunContext()) is None)


def test__EnsureDiskSpdInstalled_ReturnsNoneWhenVerificationListingFails(
    workload: WorkloadContext,
) -> None:
    workload.winVM.EnsurePath.return_value = 'C:\\DiskSpd'
    notFound = CmdRes('', '', 0, True)
    verifyFailed = CmdRes('', 'boom', 1, False)
    workload.vm.ssh.RunPowerShell.side_effect = [notFound, verifyFailed]
    workload.winVM.DownloadUtility.return_value = True
    workload.winVM.ExtractArchive.return_value = True

    assert (workload.workload._EnsureDiskSpdInstalled(NewRunContext()) is None)


def test__EnsureDiskSpdInstalled_ReturnsNoneWhenFinalTestPathFalse(
    workload: WorkloadContext,
) -> None:
    workload.winVM.EnsurePath.return_value = 'C:\\DiskSpd'
    notFound = CmdRes('', '', 0, True)
    verifyFound = CmdRes('C:\\Tools\\stress-tool.exe\n', '', 0, True)
    testPathFalse = CmdRes('False\n', '', 0, True)
    workload.vm.ssh.RunPowerShell.side_effect = [notFound, verifyFound, testPathFalse]
    workload.winVM.DownloadUtility.return_value = True
    workload.winVM.ExtractArchive.return_value = True

    assert (workload.workload._EnsureDiskSpdInstalled(NewRunContext()) is None)


def test__EnsureDiskSpdInstalled_ReturnsNoneWhenEnsurePathFails(
    workload: WorkloadContext,
) -> None:
    workload.winVM.EnsurePath.return_value = None

    assert (workload.workload._EnsureDiskSpdInstalled(NewRunContext()) is None)
    workload.vm.ssh.RunPowerShell.assert_not_called()


def test__EnsureDiskSpdInstalled_ReturnsNoneOnUnexpectedException(
    workload: WorkloadContext,
) -> None:
    workload.winVM.EnsurePath.side_effect = RuntimeError('boom')

    assert (workload.workload._EnsureDiskSpdInstalled(NewRunContext()) is None)


def test__StartDiskSpd_ReturnsFalseWhenInstallFails(
    workload: WorkloadContext,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        workload.workload, '_EnsureDiskSpdInstalled', mock.Mock(return_value=None),
    )

    result = workload.workload._StartDiskSpd(
        NewRunContext(), Path('/local/diskspd--stress.ps1'),
    )

    assert (result == (False, 'Download Failed'))
    workload.winVM.EnsurePath.assert_not_called()


def test__StartDiskSpd_ReturnsFalseWhenEnsurePathFails(
    workload: WorkloadContext,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        workload.workload, '_EnsureDiskSpdInstalled',
        mock.Mock(return_value='C:\\Tools\\stress-tool.exe'),
    )
    workload.winVM.EnsurePath.return_value = None

    result = workload.workload._StartDiskSpd(
        NewRunContext(), Path('/local/diskspd--stress.ps1'),
    )

    assert (result == (False, 'Not able to ensure diskspd script path'))
    workload.winVM.SendFile.assert_not_called()


def test__StartDiskSpd_ReturnsFalseWhenSendFileFails(
    workload: WorkloadContext,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        workload.workload, '_EnsureDiskSpdInstalled',
        mock.Mock(return_value='C:\\Tools\\stress-tool.exe'),
    )
    workload.winVM.EnsurePath.return_value = 'C:\\DiskSpd\\diskspd--stress.ps1'
    workload.winVM.SendFile.return_value = False

    result = workload.workload._StartDiskSpd(
        NewRunContext(), Path('/local/diskspd--stress.ps1'),
    )

    assert (result == (False, 'Trigger script upload failed'))
    workload.winVM.RegisterAndStartTask.assert_not_called()


@pytest.mark.parametrize('success,stderr', [(True, ''), (False, 'boom')])
def test__StartDiskSpd_ReturnsResultFromRegisterAndStartTask(
    workload: WorkloadContext,
    monkeypatch: pytest.MonkeyPatch,
    success: bool,
    stderr: str,
) -> None:
    localScript = Path('/local/diskspd--stress.ps1')
    exePath = 'C:\\Tools\\stress-tool.exe'
    diskspdLogs = 'C:\\DiskSpd\\Logs'
    run = NewRunContext()
    monkeypatch.setattr(
        workload.workload, '_EnsureDiskSpdInstalled',
        mock.Mock(return_value=exePath),
    )
    workload.winVM.EnsurePath.return_value = diskspdLogs
    workload.winVM.SendFile.return_value = True
    stdout = 'task-start-accepted\n' if success else ''
    workload.winVM.RegisterAndStartTask.return_value = CmdRes(
        stdout, stderr, (0 if success else 1), success,
    )
    workload.winVM.FindProcessIdsByCommandLine.return_value = ['4242']
    diskspdVMScript = f'{diskspdLogs}\\{run.diskspdScript}'
    expectedArgs = f'-DiskSpdExePath `"{exePath}`" -TestBaseDir `"{diskspdLogs}`" '
    expectedArgs = (
        f'{expectedArgs} {workload.cfg.taskArgs}'
        if workload.cfg.taskArgs else expectedArgs
    )

    result = workload.workload._StartDiskSpd(run, localScript)

    assert (result == (success, ('' if success else stderr)))
    workload.winVM.EnsurePath.assert_called_once_with(
        f'$env:HOMEDRIVE\\{run.taskName}',
    )
    workload.winVM.SendFile.assert_called_once_with(
        sourceFilePath=localScript,
        destFilePath=diskspdVMScript,
        verify=True,
    )
    workload.winVM.RegisterAndStartTask.assert_called_once_with(
        taskName=run.taskName,
        scriptPath=diskspdVMScript,
        args=expectedArgs,
    )
    if success:
        workload.winVM.FindProcessIdsByCommandLine.assert_called_once_with(
            procName=workload.cfg.diskspdExe,
            commandLineContains=run.runId,
        )
    else:
        workload.winVM.FindProcessIdsByCommandLine.assert_not_called()


def test__StartDiskSpd_ReturnsFalseWhenSchedulerOutputUnexpected(
    workload: WorkloadContext,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        workload.workload, '_EnsureDiskSpdInstalled',
        mock.Mock(return_value='C:\\Tools\\stress-tool.exe'),
    )
    workload.winVM.EnsurePath.return_value = 'C:\\DiskSpd\\diskspd--stress.ps1'
    workload.winVM.SendFile.return_value = True
    workload.winVM.RegisterAndStartTask.return_value = CmdRes(
        'unexpected-output\n', '', 0, True,
    )

    result = workload.workload._StartDiskSpd(
        NewRunContext(), Path('/local/diskspd--stress.ps1'),
    )

    assert (result == (
        False, "Unexpected scheduler output: 'unexpected-output\\n'",
    ))


def _MockDiskSpdStartedUpToVerification(workload: WorkloadContext, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        workload.workload, '_EnsureDiskSpdInstalled',
        mock.Mock(return_value='C:\\Tools\\stress-tool.exe'),
    )
    workload.winVM.EnsurePath.return_value = 'C:\\DiskSpd\\Logs'
    workload.winVM.SendFile.return_value = True
    workload.winVM.RegisterAndStartTask.return_value = CmdRes(
        'task-start-accepted\n', '', 0, True,
    )


def test__StartDiskSpd_ReturnsFalseWhenProcessLookupFails(
    workload: WorkloadContext,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _MockDiskSpdStartedUpToVerification(workload, monkeypatch)
    sleep = mock.Mock()
    monkeypatch.setattr(MUT.time, 'sleep', sleep)
    workload.winVM.FindProcessIdsByCommandLine.return_value = None

    result = workload.workload._StartDiskSpd(
        NewRunContext(), Path('/local/diskspd--stress.ps1'),
    )

    assert (result == (False, 'Unable to verify diskspd process in guest'))
    workload.winVM.FindProcessIdsByCommandLine.assert_called_once()
    sleep.assert_not_called()


def test__StartDiskSpd_ReturnsFalseWhenProcessNeverStarts(
    workload: WorkloadContext,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _MockDiskSpdStartedUpToVerification(workload, monkeypatch)
    sleep = mock.Mock()
    monkeypatch.setattr(MUT.time, 'sleep', sleep)
    workload.winVM.FindProcessIdsByCommandLine.return_value = []

    result = workload.workload._StartDiskSpd(
        NewRunContext(), Path('/local/diskspd--stress.ps1'),
    )

    assert (result == (False, 'DiskSpd process did not start in guest'))
    assert (workload.winVM.FindProcessIdsByCommandLine.call_count == 5)
    assert (sleep.call_count == 5)


def test__StartDiskSpd_ReturnsFalseWhenMultipleProcessesFound(
    workload: WorkloadContext,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _MockDiskSpdStartedUpToVerification(workload, monkeypatch)
    sleep = mock.Mock()
    monkeypatch.setattr(MUT.time, 'sleep', sleep)
    workload.winVM.FindProcessIdsByCommandLine.return_value = ['1234', '5678']

    result = workload.workload._StartDiskSpd(
        NewRunContext(), Path('/local/diskspd--stress.ps1'),
    )

    assert (result == (
        False, 'Found 2 diskspd processes triggered, expected 1',
    ))
    workload.winVM.FindProcessIdsByCommandLine.assert_called_once()
    sleep.assert_not_called()


def test__StartDiskSpd_RetriesUntilProcessFound(
    workload: WorkloadContext,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _MockDiskSpdStartedUpToVerification(workload, monkeypatch)
    sleep = mock.Mock()
    monkeypatch.setattr(MUT.time, 'sleep', sleep)
    workload.winVM.FindProcessIdsByCommandLine.side_effect = [[], [], ['4242']]

    result = workload.workload._StartDiskSpd(
        NewRunContext(), Path('/local/diskspd--stress.ps1'),
    )

    assert (result == (True, ''))
    assert (workload.winVM.FindProcessIdsByCommandLine.call_count == 3)
    assert (sleep.call_count == 2)


def test__StopDiskSpd_DelegatesToStopProcessByCommandLineUsingRunId(
    workload: WorkloadContext,
) -> None:
    workload.winVM.StopProcessByCommandLine.return_value = True
    run = NewRunContext()

    assert (workload.workload._StopDiskSpd(run) is True)
    workload.winVM.StopProcessByCommandLine.assert_called_once_with(
        procName=workload.cfg.diskspdExe,
        commandLineContains=run.runId,
    )


def test__StopDiskSpd_ReturnsFalseWhenStopFails(
    workload: WorkloadContext,
) -> None:
    workload.winVM.StopProcessByCommandLine.return_value = False

    assert (workload.workload._StopDiskSpd(NewRunContext()) is False)


def test__DeleteDiskSpdTask_DelegatesToWinVM(workload: WorkloadContext) -> None:
    workload.winVM.StopAndUnregisterTask.return_value = True
    run = NewRunContext()

    assert (workload.workload._DeleteDiskSpdTask(run) is True)
    workload.winVM.StopAndUnregisterTask.assert_called_once_with(
        taskName=run.taskName,
    )


def test__CleanupDiskSpd_DelegatesToWinVM(workload: WorkloadContext) -> None:
    workload.winVM.RemoveDirectory.return_value = True
    run = NewRunContext()

    assert (workload.workload._CleanupDiskSpd(run) is True)
    workload.winVM.RemoveDirectory.assert_called_once_with(run.diskspdDir)


def test_RunDiskSpd_GeneratesUniqueRunContextPerCall(
    workload: WorkloadContext,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    startDiskSpd = mock.Mock(return_value=(True, ''))
    monkeypatch.setattr(workload.workload, '_StartDiskSpd', startDiskSpd)
    monkeypatch.setattr(workload.workload, '_StopDiskSpd', mock.Mock(return_value=True))
    monkeypatch.setattr(workload.workload, '_DeleteDiskSpdTask', mock.Mock(return_value=True))
    monkeypatch.setattr(workload.workload, '_CleanupDiskSpd', mock.Mock(return_value=True))

    with workload.workload.RunDiskSpd(Path('/local/script.ps1')):
        pass
    firstRun = startDiskSpd.call_args.args[0]

    with workload.workload.RunDiskSpd(Path('/local/script.ps1')):
        pass
    secondRun = startDiskSpd.call_args.args[0]

    assert isinstance(firstRun, MUT._RunContext)
    assert (firstRun.taskName.startswith(f'{workload.cfg.taskName}-'))
    assert (firstRun.diskspdDir.startswith(f'{workload.cfg.diskspdDir}-'))
    assert (firstRun.diskspdScript.startswith('diskspd--stress-'))
    assert (firstRun != secondRun)


def test_RunDiskSpd_YieldsSelfAndCleansUpOnSuccess(
    workload: WorkloadContext,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scriptPath = Path('/local/diskspd--stress.ps1')
    startDiskSpd = mock.Mock(return_value=(True, ''))
    stopDiskSpd = mock.Mock(return_value=True)
    deleteTask = mock.Mock(return_value=True)
    cleanupDiskSpd = mock.Mock(return_value=True)
    monkeypatch.setattr(workload.workload, '_StartDiskSpd', startDiskSpd)
    monkeypatch.setattr(workload.workload, '_StopDiskSpd', stopDiskSpd)
    monkeypatch.setattr(workload.workload, '_DeleteDiskSpdTask', deleteTask)
    monkeypatch.setattr(workload.workload, '_CleanupDiskSpd', cleanupDiskSpd)

    with workload.workload.RunDiskSpd(scriptPath) as yielded:
        assert (yielded is workload.workload)

    (run, calledScriptPath) = startDiskSpd.call_args.args
    assert (calledScriptPath == scriptPath)
    stopDiskSpd.assert_called_once_with(run)
    deleteTask.assert_called_once_with(run)
    cleanupDiskSpd.assert_called_once_with(run)


def test_RunDiskSpd_RaisesRuntimeErrorWhenStartFailsButStillCleansUp(
    workload: WorkloadContext,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        workload.workload, '_StartDiskSpd', mock.Mock(return_value=(False, 'boom')),
    )
    stopDiskSpd = mock.Mock(return_value=True)
    deleteTask = mock.Mock(return_value=True)
    cleanupDiskSpd = mock.Mock(return_value=True)
    monkeypatch.setattr(workload.workload, '_StopDiskSpd', stopDiskSpd)
    monkeypatch.setattr(workload.workload, '_DeleteDiskSpdTask', deleteTask)
    monkeypatch.setattr(workload.workload, '_CleanupDiskSpd', cleanupDiskSpd)

    with pytest.raises(RuntimeError, match='Failed to trigger DiskSpd: boom'):
        with workload.workload.RunDiskSpd(Path('/local/script.ps1')):
            pass

    stopDiskSpd.assert_called_once_with(mock.ANY)
    deleteTask.assert_called_once_with(mock.ANY)
    cleanupDiskSpd.assert_called_once_with(mock.ANY)


def test_RunDiskSpd_CleansUpAndPropagatesExceptionInsideWithBlock(
    workload: WorkloadContext,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        workload.workload, '_StartDiskSpd', mock.Mock(return_value=(True, '')),
    )
    stopDiskSpd = mock.Mock(return_value=True)
    deleteTask = mock.Mock(return_value=True)
    cleanupDiskSpd = mock.Mock(return_value=True)
    monkeypatch.setattr(workload.workload, '_StopDiskSpd', stopDiskSpd)
    monkeypatch.setattr(workload.workload, '_DeleteDiskSpdTask', deleteTask)
    monkeypatch.setattr(workload.workload, '_CleanupDiskSpd', cleanupDiskSpd)
    error = ValueError('inside with')

    with pytest.raises(ValueError) as raised:
        with workload.workload.RunDiskSpd(Path('/local/script.ps1')):
            raise error

    assert (raised.value is error)
    stopDiskSpd.assert_called_once_with(mock.ANY)
    deleteTask.assert_called_once_with(mock.ANY)
    cleanupDiskSpd.assert_called_once_with(mock.ANY)


def test_RunDiskSpd_LogsWarningWhenCleanupStepReturnsFalse(
    workload: WorkloadContext,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(
        workload.workload, '_StartDiskSpd', mock.Mock(return_value=(True, '')),
    )
    monkeypatch.setattr(
        workload.workload, '_StopDiskSpd', mock.Mock(return_value=False),
    )
    deleteTask = mock.Mock(return_value=True)
    cleanupDiskSpd = mock.Mock(return_value=True)
    monkeypatch.setattr(workload.workload, '_DeleteDiskSpdTask', deleteTask)
    monkeypatch.setattr(workload.workload, '_CleanupDiskSpd', cleanupDiskSpd)

    with caplog.at_level(logging.WARNING, logger=MUT.logs.name):
        with workload.workload.RunDiskSpd(Path('/local/script.ps1')):
            pass

    deleteTask.assert_called_once_with(mock.ANY)
    cleanupDiskSpd.assert_called_once_with(mock.ANY)
    assert any(('stop DiskSpd' in message) for message in caplog.messages)


def test_RunDiskSpd_LogsExceptionWhenCleanupStepRaises(
    workload: WorkloadContext,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(
        workload.workload, '_StartDiskSpd', mock.Mock(return_value=(True, '')),
    )
    monkeypatch.setattr(
        workload.workload, '_StopDiskSpd',
        mock.Mock(side_effect=RuntimeError('stop boom')),
    )
    deleteTask = mock.Mock(return_value=True)
    cleanupDiskSpd = mock.Mock(return_value=True)
    monkeypatch.setattr(workload.workload, '_DeleteDiskSpdTask', deleteTask)
    monkeypatch.setattr(workload.workload, '_CleanupDiskSpd', cleanupDiskSpd)

    with caplog.at_level(logging.ERROR, logger=MUT.logs.name):
        with workload.workload.RunDiskSpd(Path('/local/script.ps1')):
            pass

    deleteTask.assert_called_once_with(mock.ANY)
    cleanupDiskSpd.assert_called_once_with(mock.ANY)
    assert any(('stop DiskSpd' in message) for message in caplog.messages)
