// Command devbench measures how many devices one process can run.
//
//	devbench -devices 10000 -events 1000000
//
// It creates one device per entity (default kind: integrator), generates
// synthetic events spread over the entities, dispatches them, waits for all
// devices to finish, and prints throughput and memory as JSON.
package main

import (
	"encoding/json"
	"flag"
	"fmt"
	"math/rand"
	"os"
	"runtime"
	"time"

	dev "github.com/Mizumawari/noogenesis/devices/go/device"
	"github.com/Mizumawari/noogenesis/devices/go/samples"
)

type result struct {
	Kind        string  `json:"kind"`
	Mode        string  `json:"mode"`
	Devices     int     `json:"devices"`
	Events      int     `json:"events"`
	Seconds     float64 `json:"seconds"`
	EventsPerS  float64 `json:"events_per_second"`
	Escalations int64   `json:"escalations"`
	Dropped     int64   `json:"dropped"`
	HeapMB      float64 `json:"heap_plus_stacks_mb_after"`
	BytesPerDev float64 `json:"bytes_per_device_idle"`
	Goroutines  int     `json:"goroutines"`
	GOMAXPROCS  int     `json:"gomaxprocs"`
	GoVersion   string  `json:"go_version"`
}

func heap() uint64 {
	runtime.GC()
	var m runtime.MemStats
	runtime.ReadMemStats(&m)
	return m.HeapAlloc + m.StackInuse // goroutine stacks are not in HeapAlloc
}

func main() {
	nDev := flag.Int("devices", 10000, "number of device instances (one per entity)")
	nEv := flag.Int("events", 1000000, "number of events")
	kind := flag.String("kind", "integrator", "sample device kind")
	inbox := flag.Int("inbox", 64, "queue length per goroutine")
	workers := flag.Int("workers", 0, "0: one goroutine per device; N: N worker goroutines")
	async := flag.Bool("async", true, "one goroutine per device")
	seed := flag.Int64("seed", 1, "random seed")
	flag.Parse()

	base := heap()
	specs := make([]dev.Spec, *nDev)
	for i := range specs {
		c := samples.Config{ID: fmt.Sprintf("d%05d", i), Kind: *kind,
			Entity: fmt.Sprintf("e%05d", i)}
		sp, err := c.Spec()
		if err != nil {
			fmt.Fprintln(os.Stderr, err)
			os.Exit(1)
		}
		specs[i] = sp
	}
	var escalations int64
	rt, err := dev.New(specs, func(dev.Event) { escalations++ },
		dev.Options{InboxSize: *inbox, Workers: *workers})
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}

	if *async {
		if err := rt.Start(); err != nil {
			fmt.Fprintln(os.Stderr, err)
			os.Exit(1)
		}
	}
	perDev := float64(0)
	if h := heap(); h > base {
		perDev = float64(h-base) / float64(*nDev)
	}

	rng := rand.New(rand.NewSource(*seed))
	evs := make([]dev.Event, *nEv)
	for i := range evs {
		e := rng.Intn(*nDev)
		evs[i] = dev.Event{ID: fmt.Sprintf("x%d", i), Source: "bench",
			ObservedAt: float64(i) * 0.01, Type: "minor_anomaly",
			Entity: fmt.Sprintf("e%05d", e), Magnitude: 0.5 + rng.Float64(),
			Confidence: 1, DedupKey: fmt.Sprintf("k%d", rng.Intn(6)),
			Schema: dev.SchemaVersion}
	}

	t0 := time.Now()
	for _, e := range evs {
		rt.Dispatch(e)
	}
	rt.Barrier()
	el := time.Since(t0).Seconds()
	gor := runtime.NumGoroutine()
	h := heap()
	if err := rt.Stop(); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}

	var dropped int64
	for _, hh := range rt.Health() {
		dropped += hh.Dropped
	}
	mode := "sync"
	if *async && *workers > 0 {
		mode = fmt.Sprintf("async_workers_%d", *workers)
	} else if *async {
		mode = "async_goroutine_per_device"
	}
	out := result{Kind: *kind, Mode: mode, Devices: *nDev, Events: *nEv,
		Seconds: round(el), EventsPerS: round(float64(*nEv) / el),
		Escalations: escalations, Dropped: dropped,
		HeapMB: round(float64(h) / 1e6), BytesPerDev: round(perDev),
		Goroutines: gor, GOMAXPROCS: runtime.GOMAXPROCS(0),
		GoVersion: runtime.Version()}
	enc := json.NewEncoder(os.Stdout)
	enc.SetIndent("", "  ")
	_ = enc.Encode(out)
}

func round(f float64) float64 { return float64(int64(f*100+0.5)) / 100 }
