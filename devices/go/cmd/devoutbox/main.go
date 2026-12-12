// Command devoutbox lets a consumer (a local model, an agent session, a
// person) read and acknowledge escalations that devrun appended to a
// durable outbox while the consumer was unavailable.
//
//	devoutbox -outbox esc.jsonl pending [-now T]        # live and expired entries
//	devoutbox -outbox esc.jsonl ack KEY [KEY...]        # delivery handled (not validation)
//	devoutbox -outbox esc.jsonl compact -now T -horizon H
//
// Expired entries (past their TTL at -now; default: current Unix time) are
// listed separately and must not be acted on as if current. ack and
// compact take the per-operation outbox lock (FILE.lock), waiting up to
// -lock-wait if a producer is mid-append. They never take devrun's lifetime
// FILE.producer.lock, so ack works while a live producer runs. Run compact
// only with the producer stopped: compaction can lower the highest seq in
// the file, and a live producer would then reuse lower seq values.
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
	lockWait := fs.Duration("lock-wait", 10*time.Second, "ack/compact: how long to wait for the outbox lock")
	if err := fs.Parse(args); err != nil {
		return err
	}
	if *path == "" || fs.NArg() == 0 {
		return errors.New("usage: devoutbox -outbox FILE [-lock-wait D] (pending [-now T] | ack KEY... | compact -now T -horizon H)")
	}
	ob := persist.Outbox{Path: *path, AcksPath: *path + ".acks"}
	sub := flag.NewFlagSet(fs.Arg(0), flag.ContinueOnError)
	now := sub.Float64("now", float64(time.Now().UnixNano())/1e9, "reference time")
	horizon := sub.Float64("horizon", 7*24*3600, "compact: idempotency horizon in seconds")
	if err := sub.Parse(fs.Args()[1:]); err != nil {
		return err
	}
	enc := json.NewEncoder(out)
	enc.SetIndent("", "  ")
	switch fs.Arg(0) {
	case "pending":
		live, expired, err := ob.Pending(*now)
		if err != nil {
			return err
		}
		if live == nil {
			live = []persist.Entry{}
		}
		if expired == nil {
			expired = []persist.Entry{}
		}
		return enc.Encode(map[string]any{"now": *now, "pending": live, "expired": expired})
	case "ack", "compact":
		unlock, err := persist.LockWait(*path+".lock", *lockWait)
		if err != nil {
			return err
		}
		defer unlock()
		if fs.Arg(0) == "ack" {
			if sub.NArg() == 0 {
				return errors.New("ack needs at least one key")
			}
			return ob.Ack(sub.Args())
		}
		res, err := ob.Compact(*now, *horizon)
		if err != nil {
			return err
		}
		return enc.Encode(res)
	}
	return fmt.Errorf("unknown command %q", fs.Arg(0))
}
