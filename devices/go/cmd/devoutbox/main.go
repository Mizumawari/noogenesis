// Command devoutbox lets a consumer (a local model, an agent session, a
// person) read and acknowledge escalations that devrun appended to a
// durable outbox while the consumer was unavailable.
//
//	devoutbox -outbox esc.jsonl pending [-now T]   # JSON: live and expired entries
//	devoutbox -outbox esc.jsonl ack KEY [KEY...]   # mark handled
//
// Expired entries (past their TTL at -now; default: current Unix time) are
// listed separately and must not be acted on as if current.
package main

import (
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"os"
	"time"

	"github.com/Mizumawari/noogenesis/devices/go/persist"
)

func main() {
	if err := run(os.Args[1:], os.Stdout); err != nil {
		fmt.Fprintln(os.Stderr, "devoutbox:", err)
		os.Exit(1)
	}
}

func run(args []string, out io.Writer) error {
	fs := flag.NewFlagSet("devoutbox", flag.ContinueOnError)
	path := fs.String("outbox", "", "outbox file written by devrun -outbox")
	now := fs.Float64("now", float64(time.Now().UnixNano())/1e9, "reference time for expiry")
	if err := fs.Parse(args); err != nil {
		return err
	}
	if *path == "" || fs.NArg() == 0 {
		return errors.New("usage: devoutbox -outbox FILE (pending [-now T] | ack KEY...)")
	}
	ob := persist.Outbox{Path: *path, AcksPath: *path + ".acks"}
	switch fs.Arg(0) {
	case "pending":
		rest := flag.NewFlagSet("pending", flag.ContinueOnError)
		n := rest.Float64("now", *now, "reference time for expiry")
		if err := rest.Parse(fs.Args()[1:]); err != nil {
			return err
		}
		live, expired, err := ob.Pending(*n)
		if err != nil {
			return err
		}
		if live == nil {
			live = []persist.Entry{}
		}
		if expired == nil {
			expired = []persist.Entry{}
		}
		enc := json.NewEncoder(out)
		enc.SetIndent("", "  ")
		return enc.Encode(map[string]any{"now": *n, "pending": live, "expired": expired})
	case "ack":
		if fs.NArg() < 2 {
			return errors.New("ack needs at least one key")
		}
		return ob.Ack(fs.Args()[1:])
	}
	return fmt.Errorf("unknown command %q", fs.Arg(0))
}
