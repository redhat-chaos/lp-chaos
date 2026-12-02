'''OpenShift Virtualization VirtualMachine resource handler.'''
from typing import Any, Optional

from libs.OpenShift.OCP.CLI.OC import OCcli
from libs.OpenShift.OCP.Resources import OwnInf, ResCfg, _ResCreate, _ValResCfg


def Create(
    oc: OCcli,
    resCfg: ResCfg,
    ownInf: Optional[OwnInf] = None,
    optsNewRes: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    '''
    Create or reuse a VirtualMachine from an authoritative YAML manifest.

    :param oc:          CLI client for the target OpenShift cluster.
    :param resCfg:
        Authorative mode input (see `ResCfg` for details):
            ResCfg(yaml=<authResManifest>)
    :param ownInf:      Optional ownership records for newly created VMs.
    :param optsNewRes:  Creation options, including wait condition and timeout.

    :return:            Existing or newly created resource live state.

    :raises ValueError: YAML is absent or has a different resource kind.
    :raises RuntimeError: Resource creation or resolution failed.
    '''
    if (resCfg.yaml is None):
        raise ValueError('VirtualMachine creation requires YAML.')
    _ValResCfg(resCfg, (set(), set()), (set(), set()), 'VirtualMachine')
    return _ResCreate(oc, resCfg.yaml, ownInf, optsNewRes=optsNewRes)

def getDV(
    oc: OCcli,
    vmName: str,
    ns: str
) -> str | None:
    '''
    Get the DataVolume name backing a VirtualMachine's root volume.

    Resolves the root disk as the one with `bootOrder: 1` in
    `spec.template.spec.domain.devices.disks`, then looks up the matching
    volume (by disk name) to read its DataVolume name. A VM with multiple
    disks/volumes (e.g. root plus data disks) is not assumed to list the
    root volume first.

    :param oc:      CLI client for the target OpenShift cluster.
    :param vmName:  VirtualMachine resource name.
    :param ns:      Namespace containing the VirtualMachine.

    :return:        DataVolume name, or `None` if the lookup fails.
    '''
    rootDisk = oc.Run(
        'get',
        'vm',
        vmName,
        o='jsonpath={.spec.template.spec.domain.devices.disks[?(@.bootOrder==1)].name}',
        n=ns
    )
    if not rootDisk.success or not rootDisk.stdout.strip():
        return None
    diskName = rootDisk.stdout.strip()
    dv = oc.Run(
        'get',
        'vm',
        vmName,
        o=(
            'jsonpath={.spec.template.spec.volumes[?(@.name=="'
            f'{diskName}'
            '")].dataVolume.name}'
        ),
        n=ns
    )
    if dv.success:
       return dv.stdout.strip()
    return None

def getPVC(
    oc: OCcli,
    dvName: str,
    ns: str
) -> str | None:
    '''
    Get the PersistentVolume name bound to a DataVolume's underlying PVC.

    :param oc:      CLI client for the target OpenShift cluster.
    :param dvName:  DataVolume name (shares its name with the backing PVC).
    :param ns:      Namespace containing the PVC.

    :return:        PersistentVolume name, or `None` if the lookup fails.
    '''
    pvc = oc.Run(
        'get',
        'pvc',
        dvName,
        o='jsonpath={.spec.volumeName}',
        n=ns
    )
    if pvc.success:
       return pvc.stdout.strip()
    return None

def getPVPoolImage(
    oc: OCcli,
    pvcName: str,
    ns: str
) -> list[str] | None:
    '''
    Get the Ceph/CSI pool and image name backing a PersistentVolume.

    :param oc:      CLI client for the target OpenShift cluster.
    :param pvcName: PersistentVolume name.
    :param ns:      Namespace (currently unused; lookup is cluster-scoped).

    :return:
        A `[pool, imageName]` list parsed from the PV's CSI volume
        attributes, or `None` if the lookup fails.
    '''
    poolImage = oc.Run(
        'get',
        'pv',
        pvcName,
        o='jsonpath={.spec.csi.volumeAttributes.pool},{.spec.csi.volumeAttributes.imageName}',
        n='vm-test'
    )
    if poolImage.success:
       return poolImage.stdout.strip().split(',')
    return None