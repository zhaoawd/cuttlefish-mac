package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strings"
	"sync"
	"syscall"
	"time"
)

type job struct {
	ID        string     `json:"id"`
	User      string     `json:"user"`
	Operation string     `json:"operation"`
	State     string     `json:"state"`
	Started   time.Time  `json:"started"`
	Finished  *time.Time `json:"finished,omitempty"`
	Error     string     `json:"error,omitempty"`
}
type node struct {
	sync.Mutex
	dir, cli, health string
	active           bool
	last             job
}

var requestID = regexp.MustCompile(`^[a-fA-F0-9-]{32,36}$`)

func openNode(run, cli string) (*node, *os.File, error) {
	dir := filepath.Join(run, ".cf-shared")
	if err := os.MkdirAll(dir, 0700); err != nil {
		return nil, nil, err
	}
	f, err := os.OpenFile(filepath.Join(dir, "gateway.lock"), os.O_CREATE|os.O_RDWR, 0600)
	if err != nil {
		return nil, nil, err
	}
	if err = syscall.Flock(int(f.Fd()), syscall.LOCK_EX|syscall.LOCK_NB); err != nil {
		f.Close()
		return nil, nil, errors.New("已有共享网关管理此运行目录")
	}
	n := &node{dir: dir, cli: cli, health: "检查中"}
	partials, e := filepath.Glob(filepath.Join(dir, "files", "*", ".incoming-*"))
	if e != nil {
		f.Close()
		return nil, nil, e
	}
	for _, partial := range partials {
		if e = os.Remove(partial); e != nil {
			f.Close()
			return nil, nil, e
		}
	}
	files, err := filepath.Glob(filepath.Join(dir, "*.json"))
	if err != nil {
		f.Close()
		return nil, nil, err
	}
	for _, p := range files {
		if !requestID.MatchString(strings.TrimSuffix(filepath.Base(p), ".json")) {
			continue
		}
		var j job
		b, e := os.ReadFile(p)
		if e != nil {
			f.Close()
			return nil, nil, e
		}
		if e = json.Unmarshal(b, &j); e != nil {
			f.Close()
			return nil, nil, e
		}
		if j.State == "running" {
			now := time.Now().UTC()
			j.Finished = &now
			j.State = "interrupted"
			if e = n.store(j); e != nil {
				f.Close()
				return nil, nil, e
			}
		}
		if j.Started.After(n.last.Started) {
			n.last = j
		}
	}
	return n, f, nil
}
func (n *node) store(j job) error {
	b, err := json.Marshal(j)
	if err != nil {
		return err
	}
	tmp, err := os.CreateTemp(n.dir, ".job-*")
	if err != nil {
		return err
	}
	defer os.Remove(tmp.Name())
	if _, err = tmp.Write(b); err == nil {
		err = tmp.Sync()
	}
	closeErr := tmp.Close()
	if err != nil {
		return err
	}
	if closeErr != nil {
		return closeErr
	}
	if err = os.Rename(tmp.Name(), filepath.Join(n.dir, j.ID+".json")); err != nil {
		return err
	}
	dir, err := os.Open(n.dir)
	if err != nil {
		return err
	}
	defer dir.Close()
	return dir.Sync()
}
func (n *node) command(ctx context.Context, seconds string, args ...string) (json.RawMessage, error) {
	argv := append([]string{"-B", n.cli, "--json", "--timeout", seconds, "--device", "linux-1"}, args...)
	out, err := exec.CommandContext(ctx, "python3", argv...).Output()
	var reply struct {
		OK     bool
		Result json.RawMessage
		Error  string
	}
	if decode := json.Unmarshal(out, &reply); decode != nil {
		if err != nil {
			return nil, fmt.Errorf("cfctl: %w", err)
		}
		return nil, decode
	}
	if err != nil || !reply.OK {
		return nil, fmt.Errorf("cfctl: %s", reply.Error)
	}
	return reply.Result, nil
}
func (n *node) check() {
	ctx, cancel := context.WithTimeout(context.Background(), 12*time.Second)
	defer cancel()
	b, err := n.command(ctx, "10", "device", "status")
	health := "故障"
	var state struct {
		Boot     bool `json:"boot_completed"`
		Host     bool `json:"host_running"`
		Conflict bool `json:"conflict"`
	}
	if err == nil && json.Unmarshal(b, &state) == nil && !state.Conflict {
		switch {
		case state.Boot:
			health = "在线"
		case state.Host:
			health = "启动中"
		default:
			health = "已关机"
		}
	}
	n.Lock()
	n.health = health
	n.Unlock()
}
func (n *node) beginSubmit(user, id, op string, occupied bool) (job, string, bool, bool, error) {
	n.Lock()
	defer n.Unlock()
	apk, install := n.installFile(user, op)
	if !requestID.MatchString(id) || (op != "start" && op != "stop" && op != "doctor" && !install) {
		return job{}, "", false, false, errors.New("任务参数无效")
	}
	p := filepath.Join(n.dir, id+".json")
	if b, err := os.ReadFile(p); err == nil {
		var prev job
		if e := json.Unmarshal(b, &prev); e != nil {
			return job{}, "", false, false, e
		}
		if prev.User != user || prev.Operation != op {
			return job{}, "", false, false, errors.New("请求标识已被使用")
		}
		return prev, "", false, true, nil
	} else if !os.IsNotExist(err) {
		return job{}, "", false, false, err
	}
	if n.active || (occupied && op != "doctor") {
		return job{}, "", false, false, errors.New("请等待当前任务结束并释放设备")
	}
	j := job{ID: id, User: user, Operation: op, State: "running", Started: time.Now().UTC()}
	n.active = true
	return j, apk, install, false, nil
}
func (n *node) commitSubmit(j job, apk string, install bool) error {
	if err := n.store(j); err != nil {
		n.Lock()
		n.active = false
		n.Unlock()
		return err
	}
	n.Lock()
	n.last = j
	n.Unlock()
	go func(j job) {
		ctx, cancel := context.WithTimeout(context.Background(), 21*time.Minute)
		defer cancel()
		args := []string{"device", j.Operation}
		if install {
			args = []string{"app", "install", apk}
		}
		if j.Operation == "doctor" {
			args = []string{"doctor"}
		}
		result, err := n.command(ctx, "1200", args...)
		if err == nil && j.Operation == "doctor" {
			err = os.WriteFile(filepath.Join(n.dir, j.ID+".diagnostic"), result, 0600)
		}
		if err != nil {
			j.State = "failed"
			j.Error = err.Error()
		} else {
			j.State = "succeeded"
		}
		now := time.Now().UTC()
		j.Finished = &now
		n.check()
		if err := n.store(j); err != nil {
			j.State = "failed"
			j.Error = err.Error()
		}
		n.Lock()
		n.active = false
		n.last = j
		n.Unlock()
	}(j)
	return nil
}
func (n *node) submit(user, id, op string, occupied bool) (job, error) {
	j, apk, install, existing, err := n.beginSubmit(user, id, op, occupied)
	if err != nil || existing {
		return j, err
	}
	if err := n.commitSubmit(j, apk, install); err != nil {
		return job{}, err
	}
	return j, nil
}
