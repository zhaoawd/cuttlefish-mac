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
	"strconv"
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
	dir, run, cli, device, health string
	active                        bool
	last                          job
}

var (
	requestID     = regexp.MustCompile(`^[a-fA-F0-9-]{32,36}$`)
	cvdDeviceExpr = regexp.MustCompile(`^(darwin|linux)-([1-9][0-9]*)$`)
	cvdIDExpr     = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$`)
)

func resolveCVDTarget(runDir, deviceFlag, cvdIDFlag string, portFlag int) (string, string, int, error) {
	if portFlag < 0 || portFlag > 65535 {
		return "", "", 0, errors.New("CVD WebRTC 端口无效")
	}
	flagNum := 0
	if deviceFlag != "" {
		m := cvdDeviceExpr.FindStringSubmatch(deviceFlag)
		if m == nil {
			return "", "", 0, errors.New("设备名须为 linux-<1..64> 或 darwin-<1..64>")
		}
		n, err := strconv.Atoi(m[2])
		if err != nil || n < 1 || n > 64 {
			return "", "", 0, errors.New("Cuttlefish 实例号须在 1..64 之间")
		}
		flagNum = n
	}
	if cvdIDFlag != "" && !cvdIDExpr.MatchString(cvdIDFlag) {
		return "", "", 0, errors.New("CVD WebRTC device_id 格式无效")
	}
	num := flagNum
	configPort := 0
	configDeviceID := ""
	ownSigServer := true
	hasConfig := false
	if runDir != "" {
		cfgPath := filepath.Join(runDir, "cuttlefish", "assembly", "cuttlefish_config.json")
		if data, err := os.ReadFile(cfgPath); err == nil {
			var parsed struct {
				SigPort   int `json:"webrtc_sig_server_port"`
				Instances map[string]struct {
					DeviceID       string `json:"webrtc_device_id"`
					StartSig       bool   `json:"webrtc_start_sig_server"`
					StartSigProxy  bool   `json:"webrtc_start_sig_server_proxy"`
				} `json:"instances"`
			}
			if err := json.Unmarshal(data, &parsed); err != nil {
				return "", "", 0, fmt.Errorf("解析 Cuttlefish 配置失败: %w", err)
			}
			if len(parsed.Instances) != 1 {
				return "", "", 0, errors.New("Cuttlefish 配置须仅包含单个实例")
			}
			for k, item := range parsed.Instances {
				n, err := strconv.Atoi(k)
				if err != nil || strconv.Itoa(n) != k || n < 1 || n > 64 {
					return "", "", 0, errors.New("Cuttlefish 配置实例号无效")
				}
				if flagNum != 0 && flagNum != n {
					return "", "", 0, fmt.Errorf("-device (%d) 与运行目录实例号 (%d) 不符", flagNum, n)
				}
				num = n
				configDeviceID = item.DeviceID
				ownSigServer = item.StartSig || item.StartSigProxy
			}
			configPort = parsed.SigPort
			hasConfig = true
		} else if !os.IsNotExist(err) {
			return "", "", 0, err
		}
	}
	if num == 0 {
		num = 1
	}
	device := deviceFlag
	if device == "" {
		device = fmt.Sprintf("linux-%d", num)
	}
	cvdID := cvdIDFlag
	if cvdID == "" {
		if configDeviceID != "" {
			cvdID = configDeviceID
		} else {
			cvdID = fmt.Sprintf("cvd-%d", num)
		}
	}
	port := portFlag
	if port == 0 {
		if hasConfig && !ownSigServer {
			if configPort >= 1024 && configPort <= 65535 {
				port = configPort
			} else {
				port = 8443
			}
		} else {
			port = 8443 + num - 1
		}
	}
	return device, cvdID, port, nil
}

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
	n := &node{dir: dir, run: run, cli: cli, device: "linux-1", health: "检查中"}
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
	dev := n.device
	if dev == "" {
		dev = "linux-1"
	}
	argv := append([]string{"-B", n.cli, "--json", "--timeout", seconds, "--device", dev}, args...)
	cmd := exec.CommandContext(ctx, "python3", argv...)
	if n.run != "" {
		_, number, _ := strings.Cut(dev, "-")
		cmd.Env = append(os.Environ(), "CF_RUN="+n.run, "CF_RUN_"+number+"="+n.run)
	}
	out, err := cmd.Output()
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
