export abstract class Base {
  save(): void {}

  protected log(msg: string): void {
    console.info(msg);
  }

  abstract name(): string;
}
