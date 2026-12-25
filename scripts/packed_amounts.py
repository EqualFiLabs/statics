"""Canonical basket amount vectors for transaction calldata."""

from collections.abc import Iterable


def pack_amounts(amounts: Iterable[int]) -> bytes:
    values = tuple(amounts)
    if not 1 <= len(values) <= 16:
        raise ValueError("basket amount count must be between 1 and 16")
    if any(type(amount) is not int or not 0 <= amount < 1 << 256 for amount in values):
        raise ValueError("basket amount must be a uint256")
    width = max(1, (max(values).bit_length() + 7) // 8)
    return bytes([width]) + b"".join(amount.to_bytes(width, "big") for amount in values)


def pack_amounts_hex(amounts: Iterable[int]) -> str:
    return "0x" + pack_amounts(amounts).hex()


def unpack_amounts(packed: bytes, count: int) -> tuple[int, ...]:
    if not 1 <= count <= 16 or not packed:
        raise ValueError("invalid packed basket amounts")
    width = packed[0]
    if not 1 <= width <= 32 or len(packed) != 1 + count * width:
        raise ValueError("invalid packed basket amount width or length")
    amounts = tuple(
        int.from_bytes(packed[offset:offset + width], "big")
        for offset in range(1, len(packed), width)
    )
    if pack_amounts(amounts) != packed:
        raise ValueError("nonminimal packed basket amounts")
    return amounts
