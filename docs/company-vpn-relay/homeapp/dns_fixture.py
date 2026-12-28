"""Isolated DNS fixture for the two network-namespace exits."""
import socket
import sys

import dns.message
import dns.rrset

with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as server:
    server.bind(('192.0.2.80', 53))
    while True:
        data, peer = server.recvfrom(4096)
        query = dns.message.from_wire(data)
        response = dns.message.make_response(query)
        if query.question[0].name.to_text() == 'portal.internal.example.invalid.':
            response.answer.append(dns.rrset.from_text(query.question[0].name, 10, 'IN', 'A', sys.argv[1]))
        server.sendto(response.to_wire(), peer)
