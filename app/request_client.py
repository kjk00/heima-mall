"""Resolve rate-limit client IPs through an explicitly trusted proxy chain."""
import ipaddress
import os


def _address(value):
    # Zone identifiers and address:port forms are not accepted in X-Forwarded-For.
    if '%' in value:
        raise ValueError('scoped addresses are not client identities')
    address = ipaddress.ip_address(value.strip())
    return address.ipv4_mapped if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped else address


def _network(value):
    if '%' in value:
        raise ValueError('scoped networks are not proxy networks')
    network = ipaddress.ip_network(value.strip(), strict=False)
    if isinstance(network, ipaddress.IPv6Network) and network.prefixlen >= 96 and network.network_address.ipv4_mapped:
        return ipaddress.ip_network((network.network_address.ipv4_mapped, network.prefixlen - 96))
    return network


def _peer_and_networks(request):
    peer = getattr(getattr(request, 'client', None), 'host', None) or 'unknown'
    if not isinstance(peer, str):
        return 'unknown', []
    try:
        peer_ip = _address(peer)
    except ValueError:
        return 'unknown', []
    peer = str(peer_ip)
    trusted = os.environ.get('TRUSTED_PROXY_NETWORKS')
    if trusted is None:
        trusted = os.getenv('PHOTO_SEARCH_TRUSTED_PROXY', '')
    if not trusted.strip():
        return peer, []
    try:
        networks = [_network(value) for value in trusted.split(',')]
    except ValueError:
        return peer, []
    if not any(peer_ip in network for network in networks):
        return peer, []
    return peer, networks


def _single_header(request, name):
    headers = getattr(request, 'headers', None) or {}
    if not hasattr(headers, 'get'):
        return None
    if hasattr(headers, 'getlist'):
        values = headers.getlist(name.lower())
        if len(values) != 1:
            return None
        return values[0]
    return headers.get(name.lower(), headers.get(name.title()))


def request_scheme(request, default='http'):
    """Honor a single canonical forwarded scheme only from a trusted peer."""
    _, networks = _peer_and_networks(request)
    forwarded = _single_header(request, 'x-forwarded-proto') if networks else None
    return forwarded if isinstance(forwarded, str) and forwarded in {'http', 'https'} else default


def client_host(request):
    """Use XFF only from trusted socket peers, otherwise keep their own bucket."""
    peer, networks = _peer_and_networks(request)
    if not networks:
        return peer
    forwarded = _single_header(request, 'x-forwarded-for')
    if not isinstance(forwarded, str) or not forwarded or len(forwarded) > 4096:
        return peer
    values = forwarded.split(',')
    if len(values) > 32:
        return peer
    try:
        chain = [_address(value) for value in values]
    except ValueError:
        return peer
    for address in reversed(chain):
        if not any(address in network for network in networks):
            return str(address)
    return peer
