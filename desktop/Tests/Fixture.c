// Exercise the signed executable and its resource, not a copy of a system tool.
#include <stdio.h>

int main(int argc, char **argv)
{
    if (argc != 2) return 1;
    FILE *resource = fopen(argv[1], "rb");
    if (!resource) return 2;
    int count = 0;
    while (fgetc(resource) == 'A') ++count;
    if (!feof(resource) || ferror(resource)) return 3;
    printf("%d\n", count);
    return 0;
}
