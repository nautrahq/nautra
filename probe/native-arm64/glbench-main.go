// Times go-linux running work in python:3.13-alpine, from linux.New to the result.
package main

import (
	"context"
	"fmt"
	"os"
	"sort"
	"time"

	linux "github.com/goccy/go-linux"
	"github.com/goccy/go-linux/oci"
)

func main() {
	ctx := context.Background()
	image, err := oci.Pull(ctx, "python:3.13-alpine", oci.Options{})
	if err != nil {
		panic(err)
	}
	defer image.Close()
	jit := os.Getenv("JIT") == "1"
	runs := 5
	if os.Getenv("RUNS") != "" {
		fmt.Sscan(os.Getenv("RUNS"), &runs)
	}
	for _, w := range works() {
		if os.Getenv("WORK") != "" && os.Getenv("WORK") != w.name {
			continue
		}
		var took []float64
		for i := 0; i < runs+1; i++ {
			cfg := linux.Config{Image: image}
			if jit {
				cfg.CPU.JIT = linux.BasicBlockJIT
			}
			began := time.Now()
			vm, err := linux.New(cfg)
			if err != nil {
				panic(err)
			}
			res, err := vm.Exec(ctx, w.cmd[0], w.cmd[1:]...)
			ms := float64(time.Since(began).Microseconds()) / 1000
			vm.Close()
			if err != nil {
				panic(fmt.Sprint(w.name, err))
			}
			if i == 0 {
				fmt.Fprintf(os.Stderr, "%s -> %q\n", w.name, short(res.Stdout))
				continue
			}
			took = append(took, ms)
		}
		sort.Float64s(took)
		fmt.Printf("%-22s %8.0f ms\n", w.name, took[len(took)/2])
	}
}

func short(s string) string {
	if len(s) > 60 {
		return s[:60]
	}
	return s
}
