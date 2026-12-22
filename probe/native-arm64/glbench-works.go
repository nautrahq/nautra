package main

type work struct {
	name string
	cmd  []string
}

func works() []work {
	return []work{
		{"echo x", []string{"echo", "x"}},
		{"python3 -c pass", []string{"python3", "-c", "pass"}},
		{"JSON round trips", []string{"python3", "-c", "import json\nd={'a':list(range(100)),'b':{'c':'x'*50}}\nfor _ in range(20000): d=json.loads(json.dumps(d))\nprint(len(d['a']))"}},
		{"a loop of 1,000,000", []string{"python3", "-c", "s=0\nfor i in range(1000000): s+=i\nprint(s)"}},
		{"calls, 300,000", []string{"python3", "-c", "def f(a, b):\n    return a + b\ns = 0\nfor i in range(300000): s = f(s, i)\nprint(s)"}},
		{"SHA-256 of 64 MB", []string{"python3", "-c", "import _sha2\nprint(_sha2.sha256(bytes(67108864)).hexdigest())"}},
	}
}
