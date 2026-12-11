//go:build !unix

package main

import "os"

func killSelf() { os.Exit(137) }
