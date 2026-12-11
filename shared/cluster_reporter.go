package main

import (
	"bytes"
	"context"
	"encoding/json"
	"log"
	"net/http"
	"syscall"
)

type clusterReporter struct {
	url       string
	token     string
	nodeID    string
	publicURL string
	mediaAddr string
	hostQuota int
	client    *http.Client
}

type nodeHeartbeatPayload struct {
	SlotID         string `json:"slot_id"`
	Host           string `json:"host"`
	Device         string `json:"device"`
	PublicURL      string `json:"public_url"`
	MediaAddr      string `json:"media_addr"`
	Health         string `json:"health"`
	Occupied       bool   `json:"occupied"`
	Owner          string `json:"owner"`
	AvailableBytes uint64 `json:"available_bytes"`
	HostQuota      int    `json:"host_quota,omitempty"`
}

func volumeAvailableBytes(path string) uint64 {
	if path == "" {
		return 0
	}
	var st syscall.Statfs_t
	if err := syscall.Statfs(path, &st); err != nil || st.Bsize <= 0 {
		return 0
	}
	return uint64(st.Bavail) * uint64(st.Bsize)
}

func (s *server) snapshotHeartbeat(rep *clusterReporter) nodeHeartbeatPayload {
	health := "检查中"
	if s.node != nil {
		s.node.Lock()
		health = s.node.health
		s.node.Unlock()
	}
	s.mu.Lock()
	occupied := s.current != nil
	owner := ""
	if s.current != nil && s.current.owner != nil {
		owner = s.current.owner.name
	}
	dev := s.deviceName
	if dev == "" {
		dev = "linux-1"
	}
	s.mu.Unlock()
	return nodeHeartbeatPayload{
		SlotID:         rep.nodeID + "/" + dev,
		Host:           rep.nodeID,
		Device:         dev,
		PublicURL:      rep.publicURL,
		MediaAddr:      rep.mediaAddr,
		Health:         health,
		Occupied:       occupied,
		Owner:          owner,
		AvailableBytes: volumeAvailableBytes(s.runDir),
		HostQuota:      rep.hostQuota,
	}
}

func (s *server) pushHeartbeat(ctx context.Context, rep *clusterReporter) {
	if rep == nil || rep.url == "" {
		return
	}
	payload := s.snapshotHeartbeat(rep)
	body, err := json.Marshal(payload)
	if err != nil {
		return
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, rep.url+"/api/nodes/heartbeat", bytes.NewReader(body))
	if err != nil {
		return
	}
	req.Header.Set("Content-Type", "application/json")
	if rep.token != "" {
		req.Header.Set("Authorization", "Bearer "+rep.token)
	}
	resp, err := rep.client.Do(req)
	if err != nil {
		log.Printf("cluster heartbeat error: %v", err)
		return
	}
	resp.Body.Close()
}
