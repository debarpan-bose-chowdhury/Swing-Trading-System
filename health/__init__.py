"""The health check layer: asks every other layer for its own health, through that layer's own `health` command in its own
environment, and reports one verdict. It judges nothing itself but the machine's free disk space (CONVENTIONS §7: each layer does
its own job). Standalone: the standard library only."""
