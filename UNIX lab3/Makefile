CC ?= cc
CFLAGS ?= -Wall -Wextra -pedantic -O2
OUTPUT := lab3

all: $(OUTPUT)

$(OUTPUT): lab3.c
	$(CC) $(CFLAGS) -o $(OUTPUT) lab3.c

clean:
	rm -f $(OUTPUT) build.log *.o

.PHONY: all clean
