package main

import (
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"strings"
)

const maxAPK = 128 << 20
const quota = 256 << 20

var apkName = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._-]{0,100}\.apk$`)

type upload struct {
	file          *os.File
	dest          string
	want, written int64
}

func (c *client) abortUpload() {
	c.uploadMu.Lock()
	defer c.uploadMu.Unlock()
	c.abortUploadLocked()
}

func (c *client) abortUploadLocked() {
	if c.upload != nil {
		c.upload.file.Close()
		os.Remove(c.upload.file.Name())
		c.upload = nil
	}
}
func (n *node) filesFor(user string) string {
	sum := sha256.Sum256([]byte(user))
	return filepath.Join(n.dir, "files", hex.EncodeToString(sum[:]))
}
func (s *server) fileCommand(c *client, user, role string, r request) (any, error) {
	if role != "admin" {
		return nil, errors.New("安装包管理需要管理员身份")
	}
	dir := s.node.filesFor(user)
	switch r.Action {
	case "upload":
		if !apkName.MatchString(r.Name) || r.Size <= 0 || r.Size > maxAPK || c.upload != nil {
			return nil, errors.New("安装包名称、大小或上传状态无效")
		}
		s.filesMu.Lock()
		defer s.filesMu.Unlock()
		if err := os.MkdirAll(dir, 0700); err != nil {
			return nil, err
		}
		entries, err := os.ReadDir(dir)
		if err != nil {
			return nil, err
		}
		var used int64
		for _, e := range entries {
			info, err := e.Info()
			if err != nil {
				return nil, err
			}
			used += info.Size()
		}
		if used+r.Size > quota || len(entries) >= 64 {
			return nil, errors.New("安装包空间或文件数量已达上限")
		}
		dest := filepath.Join(dir, r.Name)
		if _, err = os.Stat(dest); err == nil {
			return nil, errors.New("同名安装包已存在")
		} else if !os.IsNotExist(err) {
			return nil, err
		}
		f, err := os.CreateTemp(dir, ".incoming-*")
		if err != nil {
			return nil, err
		}
		// 预留逻辑容量，其他连接检查同一用户的剩余额度时包含这笔上传。
		c.upload = &upload{file: f, dest: dest, want: r.Size}
		if err = f.Truncate(r.Size); err != nil {
			c.abortUploadLocked()
			return nil, err
		}
		return true, nil
	case "chunk":
		u := c.upload
		if u == nil {
			return nil, errors.New("没有进行中的上传")
		}
		data, err := base64.StdEncoding.DecodeString(r.Data)
		if err != nil || len(data) == 0 || len(data) > 48<<10 || u.written+int64(len(data)) > u.want {
			c.abortUploadLocked()
			return nil, errors.New("无效的文件分块")
		}
		n, err := u.file.Write(data)
		if err != nil || n != len(data) {
			c.abortUploadLocked()
			return nil, errors.New("写入安装包失败")
		}
		u.written += int64(n)
		return u.written, nil
	case "finish":
		u := c.upload
		if u == nil {
			return nil, errors.New("没有进行中的上传")
		}
		defer c.abortUploadLocked()
		if u.written != u.want {
			return nil, errors.New("安装包长度不符")
		}
		if err := u.file.Sync(); err != nil {
			return nil, err
		}
		if _, err := u.file.Seek(0, 0); err != nil {
			return nil, err
		}
		h := sha256.New()
		if _, err := io.Copy(h, u.file); err != nil {
			return nil, err
		}
		s.filesMu.Lock()
		err := os.Link(u.file.Name(), u.dest)
		s.filesMu.Unlock()
		if err != nil {
			return nil, fmt.Errorf("保存安装包: %w", err)
		}
		return map[string]string{"name": filepath.Base(u.dest), "sha256": hex.EncodeToString(h.Sum(nil))}, nil
	case "files":
		s.filesMu.Lock()
		entries, err := os.ReadDir(dir)
		s.filesMu.Unlock()
		if err != nil && !os.IsNotExist(err) {
			return nil, err
		}
		items := []string{}
		for _, e := range entries {
			if apkName.MatchString(e.Name()) {
				items = append(items, e.Name())
			}
		}
		return items, nil
	case "deleteFile":
		if !apkName.MatchString(r.Name) {
			return nil, errors.New("安装包名称无效")
		}
		s.filesMu.Lock()
		defer s.filesMu.Unlock()
		p := filepath.Join(dir, r.Name)
		if err := os.Remove(p); err != nil {
			if os.IsNotExist(err) {
				return nil, errors.New("找不到指定安装包")
			}
			return nil, err
		}
		return map[string]string{"deleted": r.Name}, nil
	}
	return nil, errors.New("未知文件操作")
}
func (n *node) installFile(user, op string) (string, bool) {
	name, found := strings.CutPrefix(op, "install/")
	if !found || !apkName.MatchString(name) {
		return "", false
	}
	p := filepath.Join(n.filesFor(user), name)
	info, err := os.Stat(p)
	return p, err == nil && info.Mode().IsRegular()
}
