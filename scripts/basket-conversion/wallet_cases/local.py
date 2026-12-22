"""Control temporary account impersonation on the rehearsal fork."""

from contextlib import ExitStack, contextmanager


@contextmanager
def impersonated(run, actors):
    with ExitStack() as cleanup:
        for actor in dict.fromkeys(actors):
            run.rpc("anvil_impersonateAccount", [actor])
            cleanup.callback(run.rpc, "anvil_stopImpersonatingAccount", [actor])
        yield
