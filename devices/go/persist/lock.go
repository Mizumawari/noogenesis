package persist

import (
	"errors"
	"fmt"
	"time"
)

// LockWaitPoll is how often LockWait retries a contended lock.
var LockWaitPoll = 20 * time.Millisecond

// LockWait is Lock that retries while another process holds the lock, for
// up to timeout. It is meant for short per-operation critical sections
// (an outbox append, ack or compact) where a brief overlap with another
// writer is expected and must not be fatal. Errors other than ErrLocked
// are returned at once; after timeout the ErrLocked error is returned. No attempt is
// started after the deadline (one attempt is always made first).
func LockWait(path string, timeout time.Duration) (func() error, error) {
	deadline := time.Now().Add(timeout)
	for {
		unlock, err := Lock(path)
		if err == nil || !errors.Is(err, ErrLocked) {
			return unlock, err
		}
		remaining := time.Until(deadline)
		if remaining <= 0 {
			return nil, fmt.Errorf("%w (waited %s)", err, timeout)
		}
		time.Sleep(min(LockWaitPoll, remaining))
		// Never start an attempt after the deadline: a caller that gave up
		// waiting must not find itself holding the lock.
		if !time.Now().Before(deadline) {
			return nil, fmt.Errorf("%w (waited %s)", err, timeout)
		}
	}
}
