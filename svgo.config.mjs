export default {
  multipass: true,
  plugins: [
    {
      name: "preset-default",
      params: {
        overrides: {
          removeViewBox: false,
          convertPathData: {
            floatPrecision: 2,
          },
        },
      },
    },
    "removeDimensions",
  ],
};
