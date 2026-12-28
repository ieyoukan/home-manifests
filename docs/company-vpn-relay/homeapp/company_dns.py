import socket
import subprocess
from pathlib import Path

import dns.exception
import dns.message
import dns.query
import dns.rcode
import dns.rdataclass
import dns.rdatatype
import dns.resolver

from settings import ipv4

PEER_DNS = Path('/run/company-relay-peer-dns')
IP = '/usr/sbin/ip'
MARK = 0x4841
TABLE = '487'
RULE = ('pref', '14870', 'fwmark', hex(MARK), 'lookup', TABLE)


class CompanyDNSError(OSError):
    pass


def ip(*args, check=True):
    subprocess.run((IP, '-4', *args), check=check, timeout=3,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def ppp_socket(kind):
    sock = socket.socket(socket.AF_INET, kind)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_MARK, MARK)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, b'pppcorp\0')
    except OSError:
        sock.close()
        raise
    return sock


def query_server(question, server):
    try:
        with ppp_socket(socket.SOCK_DGRAM) as sock:
            sock.setblocking(False)
            return dns.query.udp(question, server, timeout=3, raise_on_truncation=True, sock=sock)
    except dns.message.Truncated:
        with ppp_socket(socket.SOCK_STREAM) as sock:
            sock.settimeout(3)
            sock.connect((server, 53))
            sock.setblocking(False)
            return dns.query.tcp(question, server, timeout=3, sock=sock)


def resolve_company(site, addresses):
    servers = []
    for address in addresses:
        try:
            server = ipv4(address)
        except ValueError:
            continue
        if server not in servers:
            servers.append(server)
    if not servers:
        raise CompanyDNSError('PPP did not supply a usable IPv4 DNS server')

    question = dns.message.make_query(site + '.', dns.rdatatype.A)
    # Route only the resolver sockets, not the entire VM, into the company VPN.
    ip('rule', 'del', *RULE, check=False)
    ip('route', 'replace', 'default', 'dev', 'pppcorp', 'table', TABLE)
    try:
        ip('rule', 'add', *RULE)
        for server in servers:
            try:
                response = query_server(question, server)
                if response.rcode() != dns.rcode.NOERROR:
                    continue
                qname = question.question[0].name
                answer = dns.resolver.Answer(qname, dns.rdatatype.A, dns.rdataclass.IN, response)
                if answer.rrset:
                    return [item.address for item in answer.rrset]
            except (OSError, dns.exception.DNSException):
                continue
    finally:
        ip('rule', 'del', *RULE, check=False)
        ip('route', 'del', 'default', 'dev', 'pppcorp', 'table', TABLE, check=False)
    raise CompanyDNSError('No IPv4 address from the VPN DNS')
