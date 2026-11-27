// lan-relay publishes an existing loopback gateway to one IPv4 client for a LAN test.
package main

import (
	"crypto/tls"
	"errors"
	"flag"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"net/http/httputil"
	"net/netip"
	"net/url"
	"strconv"
	"time"
)

type clientListener struct {
	net.Listener
	client netip.Addr
}

func (l clientListener) Accept() (net.Conn, error) {
	for {
		c, err := l.Listener.Accept()
		if err != nil {
			return nil, err
		}
		addr := c.RemoteAddr().(*net.TCPAddr).AddrPort().Addr().Unmap()
		if addr == l.client {
			return c, nil
		}
		c.Close()
	}
}

func relayMedia(c net.Conn, backend string) {
	defer c.Close()
	upstream, err := net.DialTimeout("tcp4", backend, 4*time.Second)
	if err != nil {
		log.Printf("media backend: %v", err)
		return
	}
	defer upstream.Close()
	// Either side can terminate a WebRTC session. Unblock the other copy on EOF.
	done := make(chan struct{}, 2)
	copyTo := func(dst, src net.Conn) {
		_, _ = io.Copy(dst, src)
		done <- struct{}{}
	}
	go copyTo(upstream, c)
	go copyTo(c, upstream)
	<-done
}

func testAddress(raw string) (netip.Addr, error) {
	ip, err := netip.ParseAddr(raw)
	if err != nil || !ip.Is4() || !ip.IsPrivate() {
		return netip.Addr{}, errors.New("需要单个局域网私有 IPv4 地址")
	}
	return ip, nil
}

func run() error {
	bind := flag.String("bind", "", "Mac LAN IPv4 address")
	allow := flag.String("client", "", "authorized client IPv4 address")
	cert := flag.String("cert", "", "TLS certificate in PEM format")
	key := flag.String("key", "", "TLS private key in PEM format")
	port := flag.Int("https-port", 9443, "LAN HTTPS port")
	media := flag.Int("media-port", 8791, "ICE TCP port on both the Mac and gateway")
	web := flag.Int("web-backend", 8790, "loopback HTTP gateway port")
	flag.Parse()
	host, err := testAddress(*bind)
	if err != nil {
		return err
	}
	client, err := testAddress(*allow)
	if err != nil {
		return err
	}
	for _, p := range []int{*port, *media, *web} {
		if p < 1 || p > 65535 {
			return errors.New("无效的端口")
		}
	}
	pair, err := tls.LoadX509KeyPair(*cert, *key)
	if err != nil {
		return err
	}
	listen := func(p int) (net.Listener, error) {
		listener, err := net.Listen("tcp4", net.JoinHostPort(host.String(), strconv.Itoa(p)))
		if err != nil {
			return nil, err
		}
		return clientListener{listener, client}, nil
	}
	https, err := listen(*port)
	if err != nil {
		return err
	}
	defer https.Close()
	ice, err := listen(*media)
	if err != nil {
		return err
	}
	defer ice.Close()
	target := &url.URL{Scheme: "http", Host: net.JoinHostPort("127.0.0.1", strconv.Itoa(*web))}
	proxy := &httputil.ReverseProxy{Rewrite: func(r *httputil.ProxyRequest) {
		r.SetURL(target)
		r.Out.Host = r.In.Host
		r.Out.Header.Del("X-CF-Verified-User")
	}}
	expectedHost := https.Addr().String()
	server := http.Server{ReadHeaderTimeout: 5 * time.Second, IdleTimeout: 30 * time.Second,
		TLSConfig: &tls.Config{Certificates: []tls.Certificate{pair}, MinVersion: tls.VersionTLS12},
		Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			if r.Host != expectedHost {
				http.Error(w, "未知主机", http.StatusBadRequest)
				return
			}
			w.Header().Set("Cache-Control", "no-store")
			proxy.ServeHTTP(w, r)
		})}
	failures := make(chan error, 2)
	go func() { failures <- server.ServeTLS(https, "", "") }()
	go func() {
		for {
			c, err := ice.Accept()
			if err != nil {
				failures <- err
				return
			}
			go relayMedia(c, net.JoinHostPort("127.0.0.1", strconv.Itoa(*media)))
		}
	}()
	log.Printf("client=%s https=%s media=%s", client, expectedHost, ice.Addr())
	return fmt.Errorf("listener stopped: %w", <-failures)
}
func main() {
	if err := run(); err != nil {
		log.Fatal(err)
	}
}
