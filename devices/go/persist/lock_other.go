//go:build !unix

package persist

import "errors"

// ErrLocked means another process holds the writer lock.
var ErrLocked = errors.New("locked by another process")

// Lock is not implemented on this platform: it refuses rather than
// silently allowing two writers.
func Lock(path string) (func() error, error) {
	return nil, errors.New("single-writer lock not implemented on this platform")
}
