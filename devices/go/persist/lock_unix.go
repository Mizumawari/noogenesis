//go:build unix

package persist

import (
	"errors"
	"fmt"
	"os"
	"syscall"
)

// ErrLocked means another process holds the writer lock.
var ErrLocked = errors.New("locked by another process")

// Lock takes an exclusive, non-blocking advisory lock on path (created
// 0600). It enforces one writer per state directory or outbox on this
// host; it does not fence writers on other hosts. The lock is released by
// the returned function or when the process exits, including SIGKILL.
func Lock(path string) (func() error, error) {
	f, err := os.OpenFile(path, os.O_RDWR|os.O_CREATE, 0o600)
	if err != nil {
		return nil, err
	}
	if err := syscall.Flock(int(f.Fd()), syscall.LOCK_EX|syscall.LOCK_NB); err != nil {
		f.Close()
		if errors.Is(err, syscall.EWOULDBLOCK) {
			return nil, fmt.Errorf("%s: %w", path, ErrLocked)
		}
		return nil, err
	}
	return func() error {
		syscall.Flock(int(f.Fd()), syscall.LOCK_UN)
		return f.Close()
	}, nil
}
