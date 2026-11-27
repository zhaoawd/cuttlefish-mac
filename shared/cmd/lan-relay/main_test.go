package main

import (
	"net"
	"net/netip"
	"testing"
	"time"
)

func TestSingleSourceBeforeBackend(t *testing.T) {
	for _, allowed := range []bool{false, true} {
		base, err := net.Listen("tcp4", "127.0.0.1:0")
		if err != nil {
			t.Fatal(err)
		}
		client := netip.MustParseAddr("192.168.50.10")
		if allowed {
			client = netip.MustParseAddr("127.0.0.1")
		}
		listener := clientListener{base, client}
		finished := make(chan struct{})
		go func() {
			defer close(finished)
			conn, err := listener.Accept()
			if err == nil {
				conn.Write([]byte{'Y'})
				conn.Close()
			}
		}()
		c, err := net.DialTimeout("tcp4", base.Addr().String(), time.Second)
		if err != nil {
			t.Fatal(err)
		}
		c.SetReadDeadline(time.Now().Add(time.Second))
		var b [1]byte
		n, err := c.Read(b[:])
		c.Close()
		base.Close()
		<-finished
		if allowed && (err != nil || n != 1 || b[0] != 'Y') {
			t.Fatal("allowed connection", n, err)
		}
		if !allowed && (err == nil || n != 0) {
			t.Fatal("nonmatching IP reached backend")
		}
		if e, ok := err.(net.Error); ok && e.Timeout() {
			t.Fatal("filter left connection open")
		}
	}
}
