"""Seal or verify a runnable controller without issuing any live authority."""
import argparse

from phase3.live_pilot_v1 import runtime

from . import protocol


PREVIOUS_EXECUTABLE=protocol.HERE/'inactive_executable_request.json'
PREVIOUS_EXECUTABLE_SHA256='4ed5e369933a352a2a25419cfe699d54530bb7de49c257c08789ffa0e3884972'
TARGET=protocol.HERE/'inactive_executable_request_v1_1.json'
PROPOSAL_SHA256='752114b779974f95bb6d9819bfd87b5f58222783bc2112e6cb2a04894558b946'
PROTOCOL_SHA256='b6b858147487b059c831f8beb35fb6a356c35e1a3be0c6ac3c70c9bacf4c1ba1'
NEW_CONTROLS=('.gitignore','controller.py','journal.py','operations.py','independent.py',
              'metrics.py','executable.py','CONTROLLER.md','test_controller.py')


def expected_request():
    """Build the deterministic v1.1 controller seal binding protocol and module hashes."""
    from .controller import service_readiness_limits

    if protocol.verify(PROPOSAL_SHA256)!=PROTOCOL_SHA256:
        raise PermissionError('Original scientific protocol differs')
    if runtime.file_hash(PREVIOUS_EXECUTABLE)!=PREVIOUS_EXECUTABLE_SHA256:
        raise PermissionError('Prior executable request bytes differ')
    controls=dict(runtime.read(protocol.MANIFEST)['controls'])
    for path in (protocol.PROTOCOL,protocol.MANIFEST,PREVIOUS_EXECUTABLE,
                 *(protocol.HERE/name for name in NEW_CONTROLS)):
        controls[path.relative_to(runtime.PROJECT).as_posix()]=runtime.file_hash(path)
    return dict(schema='cs5491-main-study-executable-request-v1',protocol_sha256=PROTOCOL_SHA256,
                previous_inactive_request_sha256=PROPOSAL_SHA256,controller_version='main-live-controller-v1.1',
                previous_executable_request_sha256=PREVIOUS_EXECUTABLE_SHA256,
                service_readiness_limits=service_readiness_limits(runtime.read(protocol.PROTOCOL)),
                entrypoint='phase3.main_study_v1.controller',controls=controls,
                approved=False,activation=False,generation_authorized=False,execution_authorized=False,
                audits_authorized=False,heldout_authorized=False,retries=0,parallelism=1,
                requires_explicit_phase_grants=True)


def verify_executable(expected):
    """Verify an executable request file against ``expected_request()``."""
    if not expected or runtime.file_hash(TARGET)!=expected:
        raise PermissionError('Executable request SHA-256 differs')
    request=runtime.read(TARGET)
    if request!=expected_request():
        raise PermissionError('Executable controls or authorization flags changed')
    return runtime.read(protocol.PROTOCOL),request


def main():
    """CLI entry point to freeze or verify the inactive v1.1 controller manifest."""
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=('freeze','verify'))
    parser.add_argument('--expected-sha256')
    args=parser.parse_args()
    if args.action=='freeze':
        if TARGET.exists():
            raise PermissionError('Do not regenerate a frozen executable request')
        runtime.durable(TARGET,expected_request())
    expected=runtime.file_hash(TARGET) if args.action=='freeze' else args.expected_sha256
    _,request=verify_executable(expected)
    print(expected,len(request['controls']),'sealed controls; all authorization flags inactive')


if __name__=='__main__':
    main()
