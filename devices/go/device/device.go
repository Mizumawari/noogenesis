package device

// SafetyClass limits what a device may do (see the contract).
type SafetyClass string

const (
	Observe SafetyClass = "observe" // emits facts only
	Advise  SafetyClass = "advise"  // emits escalations or recommendations
	Act     SafetyClass = "act"     // changes something outside itself; needs a host gate
)

// Manifest declares what a device consumes and produces.
type Manifest struct {
	Kind        string         `json:"kind"`
	Version     string         `json:"version"`
	Subscribes  []string       `json:"subscribes"`
	Emits       []string       `json:"emits"`
	SafetyClass SafetyClass    `json:"safety_class"`
	Params      map[string]any `json:"params"`
	Stateful    bool           `json:"state"`
	Tick        bool           `json:"tick"`
}

// Device is the contract every device implements. The runtime never calls
// one device concurrently, so implementations need no locking.
//
// The runtime assumes trusted, cooperative devices: it recovers panics but
// cannot interrupt a device that blocks or loops forever. Untrusted or
// generated code must run in a separate sandboxed process, not here.
type Device interface {
	Manifest() Manifest
	// Handle reacts to one subscribed event. Must not block on I/O.
	Handle(ev Event) []Event
	// Tick is a periodic check, used to notice that something did not happen.
	Tick(now float64) []Event
	// Snapshot and Restore persist state across restarts. Opaque to the host.
	Snapshot() ([]byte, error)
	Restore(state []byte) error
}

// Factory creates a fresh device; used for the initial start and restarts.
type Factory func() (Device, error)
